"""Optional local inference for Apple Silicon. Only 'install' downloads public files."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import secrets
import signal
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1] / ".runtime/governance-model"
MODEL = "Qwen3-4B-Q4_K_M.gguf"
SERVER = str(ROOT / "llama/llama-server")
PID = ROOT / "server.pid"
TAG = "bc640142c66e1fdd12af0bd68f40445458f3869b"
BASE = f"https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/{TAG}/"
ARCHIVE = "llama-b13368-bin-macos-arm64.tar.gz"
FILES = {
    MODEL: ("7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5",
            ["https://www.modelscope.cn/models/Qwen/Qwen3-4B-GGUF/resolve/master/" + MODEL, BASE + MODEL]),
    "Qwen3-LICENSE": ("5de36594c10839788a8c589443a8ef9d8b8d17c65a1b5807206ae037fc36c6bd", [BASE + "LICENSE"]),
    ARCHIVE: ("615d610946ca893197d29d6fe4fced29db4a65aafc06c6883617902cdf8b066c",
              ["https://github.com/ggml-org/llama.cpp/releases/download/b13368/" + ARCHIVE]),
}


def verified(path, expected):
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == expected


def install():
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        raise SystemExit("内置部署包只适配 Apple Silicon。其他平台可用已部署的兼容模型服务。")
    for name, (digest, urls) in FILES.items():
        path = ROOT / name
        if verified(path, digest):
            continue
        part = ROOT / (name + ".part")
        for url in urls:
            code = subprocess.call(["curl", "--disable", "--proto", "=https", "-fLS", "--retry", "2",
                                    "--max-time", "1800", "-o", str(part), url])
            if not code and verified(part, digest):
                part.replace(path)
                break
        else:
            raise SystemExit(name + " 下载或校验失败")
    (ROOT / "llama").mkdir(exist_ok=True)
    subprocess.run(["tar", "-xzf", ARCHIVE, "-C", "llama", "--strip-components=1"], cwd=ROOT, check=True)
    token = ROOT / "token"
    if not token.exists():
        token.write_text(secrets.token_urlsafe(32) + "\n")
    config = dict(mode="local", baseUrl="http://127.0.0.1:18089/v1", model="qwen3-4b-q4",
                  keyFile=str(token))
    (ROOT / "local.json").write_text(json.dumps(config))
    print("模型与运行包校验通过。执行 make model-start 后启动平台。")


def command():
    if not verified(ROOT / MODEL, FILES[MODEL][0]) or not (ROOT / "local.json").is_file():
        raise SystemExit("请先执行 make model-install")
    return [SERVER, "--host", "127.0.0.1", "--port", "18089", "--model", str(ROOT / MODEL),
                      "--alias", "qwen3-4b-q4", "--api-key-file", str(ROOT / "token"), "--offline",
                      "--ctx-size", "4096", "--parallel", "1", "--reasoning", "off", "--no-webui",
                      "--no-slots", "--no-cache-prompt", "--cache-ram", "0", "--sleep-idle-seconds", "300"]


def serve():
    os.execv(SERVER, command())


def managed():
    if PID.is_file() and (text := PID.read_text().strip()).isdecimal() and int(text) > 1:
        proc = subprocess.run(["ps", "-p", text, "-o", "args="], capture_output=True, text=True)
        if proc.stdout.strip().startswith(SERVER + " --host 127.0.0.1 --port 18089 "):
            return int(text)


def start():
    if managed():
        print("本机模型已启动")
        return
    args = command()
    with socket.socket() as port:
        port.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            port.bind(("127.0.0.1", 18089))
        except OSError:
            raise SystemExit("18089 端口已占用，请先核对正在运行的模型服务")
    with (ROOT/"server.log").open("wb") as log:
        child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
    PID.write_text(str(child.pid))
    for _ in range(60):
        if child.poll() is not None:
            break
        client = http.client.HTTPConnection("127.0.0.1", 18089, timeout=2)
        try:
            client.request("GET", "/v1/models", headers={"Authorization":"Bearer "+(ROOT/"token").read_text().strip()})
            reply = client.getresponse()
            if reply.status == 200 and any(m["id"]=="qwen3-4b-q4" for m in json.load(reply)["data"]):
                print("本机模型已就绪，空闲 5 分钟释放模型内存。停止请用 make model-stop。")
                return
        except (OSError, http.client.HTTPException, ValueError, KeyError):
            pass
        finally:
            client.close()
        time.sleep(1)
    if child.poll() is None:
        child.terminate()
    raise SystemExit("本机模型未能启动，请检查 .runtime/governance-model/server.log 和端口 18089")


def stop():
    pid = managed()
    if pid:
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if managed() != pid:
                break
            time.sleep(0.5)
        else:
            raise SystemExit("本机模型仍在退出中")
    PID.unlink(missing_ok=True)
    print("本项目托管的模型已停止")


if __name__ == "__main__":
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    {"install": install, "serve": serve, "start": start, "stop": stop}[sys.argv[1]]()
