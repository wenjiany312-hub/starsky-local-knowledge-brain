#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# 星空本地知识大脑 · macOS 一键安装脚本 (install-macos.command)
# 支持双击运行，也支持命令行参数用于沙盒测试：
#   ./install-macos.command --skip-model --apps-dir /tmp/a --desktop-dir /tmp/d --data-dir /tmp/u
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

SKIP_MODEL=0
SKIP_SYNC=0
NO_DESKTOP=0
NON_INTERACTIVE=0
APPS_DIR=""
DESKTOP_DIR=""
DATA_DIR=""
APP_NAME="星空知识大脑"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --skip-model) SKIP_MODEL=1 ;;
    --skip-sync) SKIP_SYNC=1 ;;
    --no-desktop) NO_DESKTOP=1 ;;
    --non-interactive|--yes) NON_INTERACTIVE=1 ;;
    --apps-dir) APPS_DIR="${2:-}"; shift ;;
    --desktop-dir) DESKTOP_DIR="${2:-}"; shift ;;
    --data-dir) DATA_DIR="${2:-}"; shift ;;
    --app-name) APP_NAME="${2:-星空知识大脑}"; shift ;;
    -h|--help)
      echo "用法: $0 [--skip-model] [--skip-sync] [--no-desktop] [--apps-dir DIR] [--desktop-dir DIR] [--data-dir DIR]"
      exit 0
      ;;
    *)
      echo "[错误] 未知参数: $1" >&2
      exit 2
      ;;
  esac
  shift
done

echo "=================================================================="
echo "  星空本地知识大脑 · macOS 一键环境部署与桌面应用组装"
echo "=================================================================="
echo "[工作目录] $SCRIPT_DIR"

# 1. 检测或安装 uv
UV_BIN="$(command -v uv || true)"
if [ -z "$UV_BIN" ]; then
  echo "[1/5] 未检测到 uv，正在从官方源自动安装 uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  UV_BIN="$(command -v uv || true)"
fi

if [ -z "$UV_BIN" ]; then
  echo "[错误] 无法定位 uv，请检查网络或手动安装：https://docs.astral.sh/uv/" >&2
  exit 1
fi
echo "[1/5] 已定位 uv: $UV_BIN ($("$UV_BIN" --version))"

# 2. 安装/校验 Python 3.12 并同步隔离 .venv 依赖
if [ "$SKIP_SYNC" -eq 0 ]; then
  echo "[2/5] 正在准备 Python 3.12 与项目隔离环境 (.venv)..."
  "$UV_BIN" python install 3.12 >/dev/null 2>&1 || true
  if [ -f "$SCRIPT_DIR/uv.lock" ]; then
    "$UV_BIN" sync --frozen --python 3.12 || "$UV_BIN" sync --python 3.12
  else
    "$UV_BIN" sync --python 3.12
  fi
else
  echo "[2/5] 已按参数 --skip-sync 跳过依赖同步，复用现有 .venv"
fi

PY_BIN="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$PY_BIN" ]; then
  echo "[错误] 未找到虚拟环境解释器：$PY_BIN" >&2
  exit 1
fi

# 3. 可选预下载本地语义向量模型（hf-mirror 优先，官方源自动回落）
if [ "$SKIP_MODEL" -eq 0 ]; then
  echo "[3/5] 正在预载本地向量模型 BAAI/bge-small-zh-v1.5（约 90MB，可用 --skip-model 跳过）..."
  # macOS Bash 3.2 在 set -u 下无法展开空数组。
  MODEL_ENV=(env)
  if [ -n "$DATA_DIR" ]; then
    MODEL_ENV+=("STARSKY_DATA_DIR=$DATA_DIR")
  fi
  if ! "${MODEL_ENV[@]}" HF_ENDPOINT="https://hf-mirror.com" "$PY_BIN" "$SCRIPT_DIR/prefetch_model.py"; then
    echo "[提示] 国内镜像预载未完成，尝试官方源回落..."
    "${MODEL_ENV[@]}" HF_ENDPOINT="https://huggingface.co" "$PY_BIN" "$SCRIPT_DIR/prefetch_model.py" || \
      echo "[提示] 向量模型暂未预载，不影响纯本地 SQLite FTS5 极速直搜，可稍后重试。"
  fi
else
  echo "[3/5] 已跳过本地向量模型预载（纯本地 SQLite FTS5 关键词直搜立即可用）"
fi

# 4. 构建图标并组装 macOS 原生 .app 与桌面图标
echo "[4/5] 正在构建应用图标并组装 ${APP_NAME}.app ..."
ICON_ARGS=("$SCRIPT_DIR/scripts/build_icons.py")
if [ -n "$APPS_DIR" ]; then
  # 沙盒构建时把图标输出到沙盒目录，不改写工作区文件
  SANDBOX_ICON_DIR="$APPS_DIR/.starsky_icons"
  "$PY_BIN" "$SCRIPT_DIR/scripts/build_icons.py" --output-dir "$SANDBOX_ICON_DIR"
  ICON_PATH="$SANDBOX_ICON_DIR/brain.icns"
else
  "$PY_BIN" "$SCRIPT_DIR/scripts/build_icons.py"
  ICON_PATH="$SCRIPT_DIR/assets/brain.icns"
fi

APP_ARGS=(
  "$SCRIPT_DIR/scripts/build_macos_app.py"
  "--project-dir" "$SCRIPT_DIR"
  "--app-name" "$APP_NAME"
  "--icon" "$ICON_PATH"
)
if [ -n "$APPS_DIR" ]; then APP_ARGS+=("--apps-dir" "$APPS_DIR"); fi
if [ -n "$DESKTOP_DIR" ]; then APP_ARGS+=("--desktop-dir" "$DESKTOP_DIR"); fi
if [ -n "$DATA_DIR" ]; then APP_ARGS+=("--data-dir" "$DATA_DIR"); fi
if [ "$NO_DESKTOP" -eq 1 ]; then APP_ARGS+=("--no-desktop"); fi

"$PY_BIN" "${APP_ARGS[@]}"

# 5. 运行跨平台环境自检
echo "[5/5] 正在执行环境自检..."
DOC_ARGS=("$SCRIPT_DIR/doctor.py")
if [ -n "$DATA_DIR" ]; then DOC_ARGS+=("--data-dir" "$DATA_DIR"); fi
"$PY_BIN" "${DOC_ARGS[@]}"

echo ""
echo "=================================================================="
echo "  [完成] 星空本地知识大脑已安装就绪！"
echo "  以后直接双击桌面或应用程序中的「${APP_NAME}.app」即可启动。"
echo "  用户配置、索引与便签默认独立存放在系统数据目录，升级不会丢失。"
echo "=================================================================="

if [ "$NON_INTERACTIVE" -eq 0 ] && [ -t 0 ]; then
  read -r -p "按回车键关闭窗口..." _
fi
