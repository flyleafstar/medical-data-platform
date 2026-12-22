#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PILOT_PORT="${1:-${PILOT_PORT:-8087}}"
python=ai-ascend-qwen/.venv/bin/python
jar=backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar
if [ ! -x "$python" ] || ! "$python" -c 'import cryptography, jsonschema, pydicom, tifffile, openslide, PIL, openpyxl, xlrd, pypdf, pypdfium2, rapidocr_onnxruntime, defusedxml, jpeg_ls, pylibjpeg, openjpeg' 2>/dev/null ||
   [ ! -d frontend-web/node_modules/@cornerstonejs/core ] ||
   [ ! -d frontend-web/node_modules/openapi-typescript ] ||
   [ frontend-web/package-lock.json -nt frontend-web/node_modules/.package-lock.json ]; then
  bash scripts/setup-dev.sh
fi
if [ ! -f "$jar" ] ||
   [ backend-java/pom.xml -nt "$jar" ] ||
   [ frontend-web/package-lock.json -nt "$jar" ] ||
   [ frontend-web/vite.config.ts -nt "$jar" ] ||
   [ -n "$(find backend-java/src/main frontend-web/src -type f -newer "$jar" -print -quit)" ]; then
  bash scripts/build.sh
fi
exec bash scripts/start.sh
