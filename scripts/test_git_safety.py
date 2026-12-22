#!/usr/bin/env python3
"""Git 安全带集成测试：仅在临时仓库回滚/推送，不操作本项目 Git 状态。

运行：python3 scripts/test_git_safety.py
不连接 GitHub；远端使用临时目录中的 bare 仓库。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
SCRIPT_NAMES = ("git-common.sh", "save.sh", "branch.sh", "rollback.sh", "push.sh")


class GitSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="medical-git-safety-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        # 不继承可能将 Git 重定向到用户真实仓库的环境变量。
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update({
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Safety Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Safety Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        })
        self.repo = self.new_repo("work")

    def command(self, *args, cwd=None, input="", ok=True):
        location = Path(cwd or self.repo).resolve()
        self.assertTrue(location.is_relative_to(self.root), "拒绝操作临时目录之外的仓库")
        result = subprocess.run(args, cwd=location, input=input, text=True, capture_output=True, env=self.env, timeout=30)
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def copy_scripts(self, repo):
        (repo / "scripts").mkdir(parents=True)
        for name in SCRIPT_NAMES:
            shutil.copy2(SOURCE / "scripts" / name, repo / "scripts" / name)
        shutil.copy2(SOURCE / "Makefile", repo / "Makefile")

    def new_repo(self, name):
        repo = self.root / name
        repo.mkdir()
        self.command("git", "-c", "init.templateDir=", "init", "-b", "main", str(repo), cwd=self.root)
        self.command("git", "config", "commit.gpgsign", "false", cwd=repo)
        self.command("git", "config", "core.hooksPath", os.devnull, cwd=repo)
        self.copy_scripts(repo)
        return repo

    def run_script(self, name, *args, input="", ok=True, cwd=None, repo=None):
        project = repo or self.repo
        return self.command("bash", str(project / "scripts" / name), *args, cwd=cwd or project, input=input, ok=ok)

    def save(self, text="first", content="one"):
        (self.repo / "example.txt").write_text(content, encoding="utf-8")
        self.run_script("save.sh", text)
        return self.command("git", "rev-parse", "HEAD").stdout.strip()

    def two_commits(self):
        first = self.save("first", "one")
        second = self.save("second", "two")
        return first, second

    def remote(self):
        remote = self.root / "remote.git"
        self.command("git", "-c", "init.templateDir=", "init", "--bare", str(remote), cwd=self.root)
        self.command("git", "remote", "add", "origin", str(remote))
        return remote

    def test_save_creates_commit_and_no_change_does_not_create_empty_commit(self):
        self.save()
        result = self.run_script("save.sh")
        self.assertIn("无改动无需提交", result.stdout)
        self.assertEqual(self.command("git", "rev-list", "--count", "HEAD").stdout.strip(), "1")

    def test_save_handles_deletions_and_changes_outside_calling_subdirectory(self):
        self.save()
        (self.repo / "example.txt").unlink()
        (self.repo / "another.txt").write_text("changed", encoding="utf-8")
        subdir = self.repo / "frontend-web"
        subdir.mkdir()
        self.run_script("save.sh", "all changes", cwd=subdir)
        self.assertEqual(self.command("git", "status", "--porcelain").stdout, "")
        self.assertNotIn("example.txt", self.command("git", "ls-tree", "--name-only", "HEAD").stdout)

    def test_save_eof_cancels_before_staging(self):
        self.save()
        (self.repo / "example.txt").write_text("unsaved", encoding="utf-8")
        before = self.command("git", "status", "--porcelain").stdout
        self.run_script("save.sh", input="")
        self.assertEqual(self.command("git", "status", "--porcelain").stdout, before)

    def test_save_failure_preserves_file_and_previous_commit(self):
        previous = self.save()
        hook_dir = self.root / "reject-hooks"
        hook_dir.mkdir()
        hook = hook_dir / "pre-commit"
        hook.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        self.command("git", "config", "core.hooksPath", str(hook_dir))
        (self.repo / "example.txt").write_text("unsaved", encoding="utf-8")
        result = self.run_script("save.sh", "blocked", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("存档未完成", result.stderr)
        self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout.strip(), previous)
        self.assertEqual((self.repo / "example.txt").read_text(), "unsaved")

    def test_branch_named_and_default(self):
        self.save()
        self.run_script("branch.sh", input="feature/my-experiment\n")
        self.assertEqual(self.command("git", "branch", "--show-current").stdout.strip(), "feature/my-experiment")
        self.run_script("branch.sh", input="\n")
        self.assertRegex(self.command("git", "branch", "--show-current").stdout.strip(), r"^feature/\d{8}-\d{6}$")

    def test_branch_invalid_duplicate_and_empty_history_are_rejected(self):
        self.assertNotEqual(self.run_script("branch.sh", "feature/first", ok=False).returncode, 0)
        self.save()
        for name in ("bad name", "--bad", "HEAD", "main"):
            with self.subTest(name=name):
                self.assertNotEqual(self.run_script("branch.sh", name, ok=False).returncode, 0)
                self.assertEqual(self.command("git", "branch", "--show-current").stdout.strip(), "main")

    def test_rollback_needs_parent_and_preserves_unsaved_changes(self):
        previous = self.save()
        (self.repo / "example.txt").write_text("unsaved", encoding="utf-8")
        result = self.run_script("rollback.sh", input="YES\nROLLBACK\n", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout.strip(), previous)
        self.assertEqual((self.repo / "example.txt").read_text(), "unsaved")

    def test_rollback_both_confirmation_steps_and_eof_preserve_changes(self):
        _, previous = self.two_commits()
        (self.repo / "example.txt").write_text("unsaved", encoding="utf-8")
        for answer in ("no\n", "YES\nno\n", "", "YES\n"):
            with self.subTest(answer=answer):
                self.run_script("rollback.sh", input=answer)
                self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout.strip(), previous)
                self.assertEqual((self.repo / "example.txt").read_text(), "unsaved")

    def test_rollback_default_returns_to_parent_and_discards_tracked_changes(self):
        first, _ = self.two_commits()
        (self.repo / "example.txt").write_text("staged", encoding="utf-8")
        self.command("git", "add", "example.txt")
        (self.repo / "example.txt").write_text("unstaged", encoding="utf-8")
        self.run_script("rollback.sh", input="YES\nROLLBACK\n")
        self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout.strip(), first)
        self.assertEqual((self.repo / "example.txt").read_text(), "one")
        self.assertEqual(self.command("git", "status", "--porcelain").stdout, "")

    def test_shallow_clone_without_parent_refuses_rollback(self):
        _, latest = self.two_commits()
        shallow = self.root / "shallow"
        self.command("git", "clone", "--depth", "1", self.repo.as_uri(), str(shallow), cwd=self.root)
        result = self.run_script("rollback.sh", input="YES\nROLLBACK\n", repo=shallow, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("git fetch --unshallow origin", result.stderr)
        self.assertEqual(self.command("git", "rev-parse", "HEAD", cwd=shallow).stdout.strip(), latest)

    def test_backup_without_origin_is_successful_guidance(self):
        result = self.run_script("push.sh")
        self.assertIn("https://github.com/new", result.stdout)
        self.assertIn("git remote add origin", result.stdout)
        self.assertIn("make backup", result.stdout)

    def test_backup_pushes_current_branch_to_local_bare_remote(self):
        latest = self.save()
        remote = self.remote()
        self.run_script("branch.sh", "feature/test-backup")
        self.run_script("push.sh")
        self.assertEqual(self.command("git", "rev-parse", "refs/heads/feature/test-backup", cwd=remote).stdout.strip(), latest)

    def test_backup_after_rollback_refuses_overwriting_remote(self):
        _, latest = self.two_commits()
        remote = self.remote()
        self.run_script("push.sh")
        self.run_script("rollback.sh", input="YES\nROLLBACK\n")
        result = self.run_script("push.sh", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不会强制覆盖远端", result.stderr)
        self.assertEqual(self.command("git", "rev-parse", "refs/heads/main", cwd=remote).stdout.strip(), latest)

    def test_script_does_not_modify_parent_repository_before_project_init(self):
        previous = self.save()
        nested = self.repo / "uninitialized-project"
        self.copy_scripts(nested)
        result = self.run_script("save.sh", "must not save parent", repo=nested, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("避免误操作", result.stderr)
        self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout.strip(), previous)

    @unittest.skipUnless(shutil.which("make"), "make is not installed")
    def test_make_commands_cover_save_rollback_and_backup(self):
        (self.repo / "example.txt").write_text("one", encoding="utf-8")
        self.command("make", "save", input="first\n")
        first = self.command("git", "rev-parse", "HEAD").stdout.strip()
        (self.repo / "example.txt").write_text("two", encoding="utf-8")
        self.command("make", "save", input="second\n")
        self.command("make", "rollback", input="YES\nROLLBACK\n")
        self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout.strip(), first)
        self.assertIn("git remote add origin", self.command("make", "backup").stdout)

    @unittest.skipUnless(shutil.which("npm"), "npm is not installed")
    def test_actual_frontend_npm_wrappers_cover_save_rollback_and_backup(self):
        package = json.loads((SOURCE / "frontend-web" / "package.json").read_text())
        for name in ("save", "branch", "rollback", "backup"):
            self.assertIn(name, package["scripts"], "前端需要提供 Git 包装命令")
        frontend = self.repo / "frontend-web"
        frontend.mkdir()
        (frontend / "package.json").write_text(json.dumps({"scripts": package["scripts"]}), encoding="utf-8")
        (self.repo / "example.txt").write_text("one", encoding="utf-8")
        self.command("npm", "run", "save", cwd=frontend, input="first\n")
        first = self.command("git", "rev-parse", "HEAD").stdout.strip()
        (self.repo / "example.txt").write_text("two", encoding="utf-8")
        self.command("npm", "run", "save", cwd=frontend, input="second\n")
        self.command("npm", "run", "rollback", cwd=frontend, input="YES\nROLLBACK\n")
        self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout.strip(), first)
        self.assertIn("git remote add origin", self.command("npm", "run", "backup", cwd=frontend).stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
