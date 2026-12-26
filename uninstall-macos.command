#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# 星空本地知识大脑 · macOS 卸载脚本 (uninstall-macos.command)
# 默认仅移除 .app 应用本体与桌面图标，保留用户数据目录（防止误删知识库配置与便签）。
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPS_DIR="$HOME/Applications"
DESKTOP_DIR="$HOME/Desktop"
DATA_DIR="${STARSKY_DATA_DIR:-$HOME/Library/Application Support/StarskyBrain}"
APP_NAME="星空知识大脑"
AUTO_YES=0
PURGE_DATA=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --apps-dir) APPS_DIR="${2:-}"; shift ;;
    --desktop-dir) DESKTOP_DIR="${2:-}"; shift ;;
    --data-dir) DATA_DIR="${2:-}"; shift ;;
    --app-name) APP_NAME="${2:-星空知识大脑}"; shift ;;
    --yes|-y) AUTO_YES=1 ;;
    --purge-data) PURGE_DATA=1 ;;
    -h|--help)
      echo "用法: $0 [--apps-dir DIR] [--desktop-dir DIR] [--data-dir DIR] [--yes] [--purge-data]"
      exit 0
      ;;
    *)
      echo "[错误] 未知参数: $1" >&2
      exit 2
      ;;
  esac
  shift
done

APP_BUNDLE="$APPS_DIR/${APP_NAME}.app"
DESKTOP_LINK="$DESKTOP_DIR/${APP_NAME}.app"
RUNTIME_JSON="$DATA_DIR/runtime.json"

echo "=================================================================="
echo "  星空本地知识大脑 · macOS 卸载程序"
echo "=================================================================="
echo "将移除应用本体：$APP_BUNDLE"
echo "将移除桌面图标：$DESKTOP_LINK"
if [ "$PURGE_DATA" -eq 1 ]; then
  echo "[警告] 已指定 --purge-data，将同时删除用户数据目录：$DATA_DIR"
else
  echo "[安全保留] 用户数据目录将被保留：$DATA_DIR"
fi
echo ""

if [ "$AUTO_YES" -eq 0 ] && [ -t 0 ]; then
  read -r -p "确认继续卸载？输入 y 确认，其它键取消: " CONFIRM
  if [ "$CONFIRM" != "y" ] && [ "$CONFIRM" != "Y" ]; then
    echo "已取消卸载。"
    exit 0
  fi
fi

# 1. 若目标数据目录存在运行中实例，先优雅停止
if [ -f "$RUNTIME_JSON" ]; then
  PY_BIN="$SCRIPT_DIR/.venv/bin/python"
  if [ ! -x "$PY_BIN" ]; then PY_BIN="$(command -v python3 || true)"; fi
  if [ -n "$PY_BIN" ]; then
    PID="$("$PY_BIN" -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("pid",""))' "$RUNTIME_JSON" 2>/dev/null || true)"
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
      echo "[停止服务] 正在优雅关闭运行中的实例 (PID $PID)..."
      kill -TERM "$PID" 2>/dev/null || true
      sleep 0.5
    fi
    rm -f "$RUNTIME_JSON"
  fi
fi

# 2. 移除桌面快捷图标
if [ -L "$DESKTOP_LINK" ] || [ -e "$DESKTOP_LINK" ]; then
  rm -rf "$DESKTOP_LINK"
  echo "[OK] 已移除桌面图标：$DESKTOP_LINK"
else
  echo "[跳过] 未发现桌面图标：$DESKTOP_LINK"
fi

# 3. 移除 .app 应用本体
if [ -L "$APP_BUNDLE" ] || [ -e "$APP_BUNDLE" ]; then
  rm -rf "$APP_BUNDLE"
  echo "[OK] 已移除应用本体：$APP_BUNDLE"
else
  echo "[跳过] 未发现应用本体：$APP_BUNDLE"
fi

# 4. 默认保留用户数据目录
if [ "$PURGE_DATA" -eq 1 ]; then
  if [ -d "$DATA_DIR" ]; then
    rm -rf "$DATA_DIR"
    echo "[OK] 已按 --purge-data 删除用户数据目录：$DATA_DIR"
  fi
else
  echo "[已保留] 你的配置、索引与便签贴安全保存在：$DATA_DIR"
  echo "        如需彻底清理，可手动删除该目录或使用 --purge-data 重新运行。"
fi

echo "=================================================================="
echo "  卸载完成。"
echo "=================================================================="
