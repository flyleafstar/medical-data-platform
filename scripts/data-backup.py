#!/usr/bin/env python3
"""Offline H2 + research SQLite and files, with restore into a new directory only."""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DB = "research/research.sqlite3"
MAX_BYTES = 5 * 1024**3
MAX_MANIFEST = 16 * 1024**2


@contextlib.contextmanager
def data_lock(folder):
    try:
        import fcntl
    except ImportError as e:
        raise ValueError('数据备份工具目前支持 macOS/Linux；Windows 请使用数据库原生备份工具。') from e
    if not folder.is_dir():
        raise ValueError('数据目录不存在。')
    with (folder / 'service.lock').open('a+b') as lock:
        try:
            fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise ValueError('服务仍在使用数据目录，请先执行 bash scripts/stop.sh。') from e
        try:
            yield
        finally:
            fcntl.lockf(lock, fcntl.LOCK_UN)


def allowed(name):
    path = PurePosixPath(name)
    if path.is_absolute() or str(path) != name or any(p in ('..', '.', '') for p in path.parts) or '\\' in name:
        return False
    return (name in ('database.mv.db', 'keys/pilot.key', RESEARCH_DB)
            or (len(path.parts) == 2 and path.parts[0] == 'files' and path.suffix == '.enc')
            or (len(path.parts) >= 3 and path.parts[:2] == ('research', 'uploads')))


def snapshot_sqlite(source, target):
    # SQLite backup also captures committed pages that have not yet left the WAL.
    with contextlib.closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as live:
        with contextlib.closing(sqlite3.connect(target)) as snapshot:
            live.backup(snapshot)
            if snapshot.execute("PRAGMA quick_check").fetchone() != ('ok',):
                raise ValueError('科研库完整性检查未通过，已中止备份。')
            if not snapshot.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspaces'").fetchone():
                raise ValueError('科研库缺少工作空间表，无法备份。')


def sha(path):
    result = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def verify_research_files(db, key, names):
    # A directory listing cannot tell whether an indexed original is already missing.
    def normalized(name):
        return unicodedata.normalize('NFC', name)

    available = {normalized(name) for name in names}
    with contextlib.closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
        binding = conn.execute("SELECT fingerprint FROM pilot_binding WHERE id=1").fetchone()
        if binding != (sha(key),):
            raise ValueError('科研库与单院密钥不匹配，无法确认数据完整性。')
        for tenant, batch, count, metadata in conn.execute(
                "SELECT tenant_id, batch_id, file_count, manifest_json FROM import_batches "
                "WHERE storage_path != 'builtin://seed' AND file_count > 0"):
            entries = json.loads(metadata)
            if not isinstance(entries, list) or len(entries) != count:
                raise ValueError('科研库的上传清单不完整。')
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get('relativePath'), str):
                    raise ValueError('科研上传清单缺少文件路径。')
                path = normalized(f"research/uploads/{tenant}/{batch}/{entry['relativePath']}")
                if not allowed(path) or path not in available:
                    raise ValueError('科研库缺少登记的上传原件。请核对数据目录。')


def backup(folder, destination):
    folder = folder.resolve()
    destination = destination.resolve()
    if destination.is_relative_to(folder):
        raise ValueError('备份文件必须放在数据目录外。')
    if destination.exists():
        raise ValueError('目标文件已存在，不覆盖旧备份。')
    with data_lock(folder), tempfile.TemporaryDirectory(prefix="pilot-snapshot-") as tmp:
        files = {}
        for path in folder.rglob('*'):
            if path.is_symlink():
                raise ValueError('数据目录含符号链接，已停止备份。')
            if path.is_file() and allowed(path.relative_to(folder).as_posix()):
                files[path.relative_to(folder).as_posix()] = path
        names = set(files)
        if not {'database.mv.db', 'keys/pilot.key'} <= names:
            raise ValueError('缺少数据库或本地密钥，无法生成完整备份。')
        integrated = (folder / 'research').exists()
        if integrated:
            if RESEARCH_DB not in files:
                raise ValueError('科研数据目录缺少数据库，已中止备份。')
            snapshot = Path(tmp) / 'research.sqlite3'
            snapshot_sqlite(files[RESEARCH_DB], snapshot)
            verify_research_files(snapshot, files['keys/pilot.key'], files)
            files[RESEARCH_DB] = snapshot
        manifest = {
            'format': 2 if integrated else 1,
            'mode': 'LOCAL_INTEGRATED' if integrated else 'LOCAL_H2',
            'createdAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'files': {name: {'sha256': sha(p), 'size': p.stat().st_size} for name, p in files.items()}
        }
        encoded = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
        if len(encoded) > MAX_MANIFEST or sum(f['size'] for f in manifest['files'].values()) + len(encoded) > MAX_BYTES:
            raise ValueError('超过本地试点可恢复大小上限，请另行安排完整备份。')
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp = tempfile.mkstemp(prefix='.backup-', dir=destination.parent)
        os.close(fd)
        try:
            with zipfile.ZipFile(temp, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('manifest.json', encoded)
                for name, path in files.items():
                    archive.write(path, name)
            # Hard-link publication refuses overwrite even if destination appeared meanwhile.
            os.link(temp, destination)
            destination.chmod(0o600)
        finally:
            Path(temp).unlink(missing_ok=True)
    return manifest


def restore(source, destination):
    source = source.resolve()
    destination = destination.resolve()
    if destination.exists():
        raise ValueError('恢复目录必须是尚不存在的新目录，原数据不会被覆盖。')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(source) as archive:
        infos = archive.infolist()
        names = [i.filename for i in infos]
        if len(names) != len(set(names)) or 'manifest.json' not in names:
            raise ValueError('备份清单缺失或包含重复文件。')
        if archive.getinfo('manifest.json').file_size > MAX_MANIFEST:
            raise ValueError('备份清单过大。')
        manifest = json.loads(archive.read('manifest.json'))
        if not isinstance(manifest, dict):
            raise ValueError('备份清单必须是对象。')
        files = manifest.get('files', {})
        version = (manifest.get('format'), manifest.get('mode'))
        if version not in ((1, 'LOCAL_H2'), (2, 'LOCAL_INTEGRATED')) or not isinstance(files, dict):
            raise ValueError('不支持的备份格式。')
        if version[0] == 2 and RESEARCH_DB not in files:
            raise ValueError('合并版备份缺少科研数据库。')
        if version[0] == 1 and any(key.startswith("research/") for key in files):
            raise ValueError('旧版备份不能包含科研库文件。')
        if set(names) != set(files) | {'manifest.json'} or not {'database.mv.db','keys/pilot.key'} <= set(files):
            raise ValueError('备份内容与清单不一致。')
        if sum(i.file_size for i in infos) > MAX_BYTES:
            raise ValueError('超过本地试点备份大小上限。')
        with tempfile.TemporaryDirectory(prefix='.restore-', dir=destination.parent) as temp:
            staging = Path(temp) / 'data'
            staging.mkdir(mode=0o700)
            for name, entry in files.items():
                if not isinstance(entry, dict) or type(entry.get('size')) is not int or entry['size'] < 0 or not isinstance(entry.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', entry['sha256']):
                    raise ValueError('备份清单的文件大小或摘要格式不正确。')
                info = archive.getinfo(name)
                if not allowed(name) or stat.S_ISLNK(info.external_attr >> 16) or info.file_size != entry.get('size'):
                    raise ValueError('备份包含非法路径、链接或错误大小。')
                path = staging / name
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with archive.open(name) as reader, path.open('xb') as writer:
                    shutil.copyfileobj(reader, writer)
                path.chmod(0o600)
                if sha(path) != entry.get('sha256'):
                    raise ValueError('文件摘要不匹配，恢复已取消。')
            if version[0] == 2:
                verify_research_files(staging / RESEARCH_DB, staging / 'keys/pilot.key', files)
            # The target is a new directory; never replace an existing data directory.
            destination.mkdir(mode=0o700)
            try:
                for path in staging.iterdir():
                    shutil.move(str(path), destination / path.name)
            except Exception:
                shutil.rmtree(destination)
                raise
    return manifest


def main():
    parser = argparse.ArgumentParser(description='停服后备份本地试点数据；恢复到新目录。备份含数据库和密钥，请保存在受控位置。')
    sub = parser.add_subparsers(dest='action', required=True)
    b = sub.add_parser('backup')
    b.add_argument('--data-dir', type=Path, default=Path(os.environ.get('PILOT_DATA_DIR', ROOT / '.data')))
    b.add_argument('--output', type=Path, default=ROOT / 'backups' / f'pilot-{time.strftime("%Y%m%d-%H%M%S")}.zip')
    r = sub.add_parser('restore')
    r.add_argument('archive', type=Path)
    r.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == 'backup':
            result = backup(args.data_dir,args.output)
            print(f'已备份 {len(result["files"])} 个文件：{args.output}')
        else:
            result = restore(args.archive,args.destination)
            print(f'已校验并恢复 {len(result["files"])} 个文件到新目录：{args.destination}')
            print('设置 PILOT_DATA_DIR 指向新目录启动，核对数据后再决定如何处理旧目录。')
    except (OSError, ValueError, KeyError, sqlite3.Error, zipfile.BadZipFile) as e:
        print(f'未完成：{e}',file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
