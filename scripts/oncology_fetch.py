"""Download pinned MSK-CHORD 2024 and I-SPY 1 clinical, outcome and manifest files."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "output/oncology/sources"
MANIFEST = ROOT / "tests/fixtures/oncology/sources.json"


def matches(path, item):
    if not path.is_file() or path.stat().st_size != item["size"]:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == item["sha256"]


def curl(url, *opts):
    return subprocess.run(["curl", "--silent", "--show-error", "--fail", "--location", "--proto", "=https",
                           "--retry", "4", "--retry-all-errors", "--retry-delay", "2", "--max-time", "600",
                           "--connect-timeout", "15", *opts, url], stdout=subprocess.PIPE)


def git_lfs(item, tmp):
    # cBioPortal/datahub's .lfsconfig names the publisher's own LFS server.
    query = {"operation": "download", "transfers": ["basic"],
             "objects": [{"oid": item["sha256"], "size": item["size"]}]}
    res = curl("https://nsssw8k94d.execute-api.us-east-1.amazonaws.com/objects/batch",
               "-H", "Content-Type: application/vnd.git-lfs+json", "-H", "Accept: application/vnd.git-lfs+json",
               "--data", json.dumps(query))
    if res.returncode:
        raise ValueError("发布方 Git LFS 暂时无法连接")
    obj, = json.loads(res.stdout)["objects"]
    url = obj["actions"]["download"]["href"]
    if obj["oid"] != item["sha256"] or not (urlparse(url).hostname or "").endswith(".amazonaws.com"):
        raise ValueError("Git LFS 地址或内容标识不符")
    return curl(url, "--max-filesize", str(item["size"]), "-o", str(tmp)).returncode


def fetch(item, offline):
    path = SOURCES / item["file"]
    if path.exists():
        if not matches(path, item):
            raise ValueError(f"{path.name} 缓存已变更，请单独核对，未覆盖文件")
        return
    if offline:
        raise FileNotFoundError(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    fd, file = tempfile.mkstemp(dir=path.parent)
    os.close(fd)
    tmp = Path(file)
    try:
        lfs = "media.githubusercontent.com" in item["url"]
        if path.name in ("data_mutations.txt", "data_sv.txt") or (
                curl(item["url"], "--max-filesize", str(item["size"]), "-o", str(tmp)).returncode and lfs):
            git_lfs(item, tmp)
        if not matches(tmp, item):
            raise ValueError(f"{path.name} 长度或 SHA-256 不符")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    items = json.loads(MANIFEST.read_text())
    with ThreadPoolExecutor(4) as executor:
        list(executor.map(lambda item: fetch(item, args.offline), items))
    print(f"已验证 {len(items)} 份文件，共 {sum(i['size'] for i in items):,} 字节。影像另用 oncology_images.py。")


if __name__ == "__main__":
    main()
