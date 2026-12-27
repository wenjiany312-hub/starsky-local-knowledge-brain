#!/bin/bash
# Called by the native launcher. Never write inside the signed app.
set -euo pipefail
umask 077
cd "$(dirname "$0")/program"
runtime="$1"
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export UV_PROJECT_ENVIRONMENT="$runtime/venv"
export UV_PYTHON_INSTALL_DIR="$runtime/python"
export UV_NO_CONFIG=1 PYTHONDONTWRITEBYTECODE=1
py="$runtime/venv/bin/python"
if [[ ! -x "$py" || ! -f "$runtime/ready" ]]; then
  mkdir -p "$runtime"
  stage=$(mktemp -d "$runtime/bootstrap.XXXXXXXX")
  trap 'rm -rf "$stage"' EXIT
  echo "正在准备 uv、Python 3.12 和锁定依赖…"
  curl --fail --location --silent --show-error --proto '=https' --proto-redir '=https' --retry 2 \
    https://github.com/astral-sh/uv/releases/download/0.13.5/uv-aarch64-apple-darwin.tar.gz -o "$stage/uv.tar.gz"
  (cd "$stage"; echo '743f85035a1996ecb350659e01cd9faea9709829be09b1b4b03c73eaf3c9cd73  uv.tar.gz' | shasum -a 256 -c -)
  tar -xzf "$stage/uv.tar.gz" -C "$stage" uv-aarch64-apple-darwin/uv
  uv="$stage/uv-aarch64-apple-darwin/uv"
  "$uv" python install 3.12 --no-bin
  "$uv" sync --frozen --managed-python --python 3.12 --no-dev
  "$py" -B -E -s -c 'import fastapi, uvicorn, httpx, sqlite3, numpy, onnxruntime'
  touch "$runtime/ready"
  rm -rf "$stage"
  trap - EXIT
fi
exec "$py" -B -E -s launcher_service.py
