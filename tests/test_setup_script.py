"""准备脚本回归：使用临时项目与假工具，不下载或修改系统工具。"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]


class SetupScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pilot-setup-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "scripts").mkdir()
        (self.root / "bin").mkdir()
        for name in ("setup-dev.sh", "toolchain-env.sh"):
            shutil.copy2(SOURCE / "scripts" / name, self.root / "scripts" / name)
        self.write("bin/node", "pass")
        self.write("bin/npm", "pass")
        self.write("ai-ascend-qwen/.venv/bin/python", """
import sys
from pathlib import Path
root = Path(__file__).resolve().parents[3]
marker = root / 'pip-ready'
args = sys.argv[1:]
if args[:2] == ['-m', 'ensurepip']:
    marker.touch()
    (root / 'pip-repaired').touch()
elif args[:3] == ['-m', 'pip', '--version']:
    sys.exit(0 if marker.exists() else 1)
elif args[:3] == ['-m', 'pip', 'install']:
    if not marker.exists(): sys.exit(1)
    (root / 'dependencies-installed').touch()
""")
        self.write("scripts/bootstrap-tools.py", """
import sys
from pathlib import Path
root = Path.cwd()
(root / 'bootstrap-ran').touch()
tools = {
 '.tools/jdk/bin/java': 'import sys; print("java.specification.version = 21", file=sys.stderr)',
 '.tools/jdk/bin/javac': 'print("javac 21.0.1")',
 '.tools/maven/bin/mvn': 'print("Apache Maven 3.9.9")',
}
for name, body in tools.items():
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!' + sys.executable + '\\n' + body + '\\n')
    path.chmod(0o755)
""")

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!" + sys.executable + "\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def system_tools(self, java=21, maven="3.9.9"):
        self.write("bin/java", f'import sys; print("java.specification.version = {java}", file=sys.stderr)')
        self.write("bin/javac", f'print("javac {java}.0.1")')
        self.write("bin/mvn", f'print("Apache Maven {maven}")')

    def run_setup(self):
        env = dict(os.environ)
        env.pop("JAVA_HOME", None)
        env["PATH"] = str(self.root / "bin") + os.pathsep + "/usr/bin:/bin"
        env["PILOT_PYTHON"] = sys.executable
        result = subprocess.run(["/bin/bash", "scripts/setup-dev.sh"], cwd=self.root, env=env, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.root / "dependencies-installed").exists())
        return result

    def test_installed_java_17_triggers_local_jdk_bootstrap(self):
        self.system_tools(java=17)
        self.run_setup()
        self.assertTrue((self.root / "bootstrap-ran").exists())

    def test_installed_maven_too_old_triggers_local_tools(self):
        self.system_tools(maven="3.3.9")
        self.run_setup()
        self.assertTrue((self.root / "bootstrap-ran").exists())

    def test_existing_venv_without_pip_is_repaired_without_reinstalling_tools(self):
        self.system_tools()
        result = self.run_setup()
        self.assertFalse((self.root / "bootstrap-ran").exists())
        self.assertTrue((self.root / "pip-repaired").exists())
        self.assertIn("项目 Python 环境缺少 pip", result.stdout)


if __name__ == "__main__":
    unittest.main()
