#!/usr/bin/env python3
"""Install a verified project-local JDK/Maven; no system package changes."""
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / '.tools'
LOCK = json.loads((ROOT / 'scripts/toolchain-lock.json').read_text())


def install(item, target, digest_name):
    if target.is_dir():
        print(f'已存在工具目录：{target.name}', flush=True)
        return
    TOOLS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TOOLS, prefix='download-') as temp:
        folder = Path(temp)
        archive = folder / 'package.tar.gz'
        print(f'正在下载并校验 {target.name}…', flush=True)
        subprocess.run(['curl', '--fail', '--location', '--retry', '2', '--connect-timeout', '20', '--max-time', '600', '--silent', '--show-error', '--output', str(archive), item['url']], check=True)
        digest = hashlib.new(digest_name)
        with archive.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != item[digest_name]:
            raise RuntimeError('下载文件校验失败，已停止安装，请检查网络后重试。')
        extracted = folder / 'unpacked'
        extracted.mkdir()
        with tarfile.open(archive) as tar:
            if hasattr(tarfile, 'data_filter'):
                tar.extractall(extracted, filter='data')
            else:
                raise RuntimeError('请使用 Python 3.12 或更新版进行安全解压；也可自行安装 JDK 21 和 Maven。')
        roots = list(extracted.iterdir())
        if len(roots) != 1 or not roots[0].is_dir():
            raise RuntimeError('安装包结构不符合预期。')
        shutil.move(str(roots[0]), target)
        print(f'已安装并通过 {digest_name} 校验：{target.name}', flush=True)


def main():
    system = platform.system()
    arch = platform.machine().lower()
    key = f'{system}-{arch}'
    if key not in LOCK['jdk']:
        raise RuntimeError('自动安装支持 macOS/Linux 的 Intel 与 ARM；Windows 请安装 JDK 21 和 Maven 后使用 Git Bash。')
    install(LOCK['jdk'][key], TOOLS / 'jdk', 'sha256')
    install(LOCK['maven'], TOOLS / 'maven', 'sha512')
    java_home = TOOLS / 'jdk' / ('Contents/Home' if system == 'Darwin' else '')
    subprocess.run([str(java_home / 'bin/java'), '-version'], check=True)
    (TOOLS / 'installed.json').write_text(json.dumps({'jdk': LOCK['jdkVersion'], 'maven': LOCK['maven']['version'], 'platform': key}, indent=2) + '\n')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        print(f'工具准备未完成：{error}', file=sys.stderr)
        sys.exit(1)
