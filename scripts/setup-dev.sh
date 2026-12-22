#!/usr/bin/env bash
set -euo pipefail
PILOT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PILOT_ROOT"
if [ -z "${PILOT_PYTHON:-}" ]; then
  if command -v python3.12 >/dev/null; then PILOT_PYTHON=python3.12; else PILOT_PYTHON=python3; fi
fi
command -v "$PILOT_PYTHON" >/dev/null || { echo '请先安装 Python 3.12 或更新版本。'; exit 1; }
"$PILOT_PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else "请使用 Python 3.12 或更新版本，可设置 PILOT_PYTHON 指定解释器。")'
command -v node >/dev/null || { echo '请先安装 Node.js 22 或更新的 LTS 版本。'; exit 1; }
command -v npm >/dev/null || { echo '未找到 npm，请检查 Node.js 安装。'; exit 1; }
node -e 'const [major,minor]=process.versions.node.split(".").map(Number); if(major<22||(major===22&&minor<12)){console.error("请使用 Node.js 22.12 或更新的 LTS 版本。"); process.exit(1);}'
source "$PILOT_ROOT/scripts/toolchain-env.sh"
toolchain_ready() {
  "$PILOT_PYTHON" - <<'PY'
import os, re, shutil, subprocess, sys
try:
    if any(shutil.which(tool) is None for tool in ('java', 'javac', 'mvn')):
        sys.exit(1)
    if os.environ.get('JAVA_HOME') and not os.path.isfile(os.path.join(os.environ['JAVA_HOME'], 'bin', 'java')):
        sys.exit(1)
    java = subprocess.run(['java', '-XshowSettings:properties', '-version'], capture_output=True, text=True, check=True).stderr
    version = re.search(r'java\.specification\.version\s*=\s*(\S+)', java)
    compiler = subprocess.run(['javac', '-version'], capture_output=True, text=True, check=True)
    javac = re.search(r'javac\s+(\d+)', compiler.stdout + compiler.stderr)
    maven = subprocess.run(['mvn', '-version'], capture_output=True, text=True, check=True)
    mvn = re.search(r'Apache Maven\s+(\d+)\.(\d+)\.(\d+)', maven.stdout + maven.stderr)
    ready = version and version.group(1) == '21' and javac and javac.group(1) == '21' and mvn and tuple(map(int, mvn.groups())) >= (3, 6, 3)
    sys.exit(0 if ready else 1)
except (OSError, subprocess.CalledProcessError):
    sys.exit(1)
PY
}
if ! toolchain_ready; then
  echo '现有 Java/Maven 缺失或版本不适用，正在准备项目内的 Java 21 与 Maven。'
  "$PILOT_PYTHON" scripts/bootstrap-tools.py
  source "$PILOT_ROOT/scripts/toolchain-env.sh"
fi
if ! toolchain_ready; then
  echo '项目工具仍不可用，请检查上方提示与 .tools 目录；没有修改系统工具。' >&2
  exit 1
fi
java -version
mvn -version
npm --prefix frontend-web ci --ignore-scripts --no-audit --no-fund
if [ ! -x ai-ascend-qwen/.venv/bin/python ]; then "$PILOT_PYTHON" -m venv ai-ascend-qwen/.venv; fi
ai-ascend-qwen/.venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else "项目 Python 环境版本过旧，请移走 ai-ascend-qwen/.venv 后重新运行 make setup。")'
if ! ai-ascend-qwen/.venv/bin/python -m pip --version >/dev/null 2>&1; then
  echo '项目 Python 环境缺少 pip，正在补齐。'
  if ! ai-ascend-qwen/.venv/bin/python -m ensurepip --upgrade; then
    echo '无法补齐 pip。请检查 Python 安装，或移走项目 .venv 后重新运行 make setup。' >&2
    exit 1
  fi
fi
ai-ascend-qwen/.venv/bin/python -m pip install -r ai-ascend-qwen/requirements.txt -r backend-python/requirements.txt
echo '开发依赖准备完成。下一步：bash scripts/build.sh，然后 bash scripts/start.sh。'
