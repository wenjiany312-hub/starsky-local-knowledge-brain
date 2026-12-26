"""星空本地知识大脑 · 跨平台启动器（统一读取配置端口与用户数据目录）。"""
from __future__ import annotations

import os
import platform
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import config_io
from app_paths import ensure_config_exists, get_log_file

# 修复在 Windows pythonw 下 stdout/stderr 为 None 导致第三方库写入崩溃的问题
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")


def log(msg: str) -> None:
    try:
        log_file = get_log_file()
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def get_port() -> int:
    cfg = config_io.load_config(ensure_config_exists())
    return cfg.getint("SYSTEM", "port", fallback=8000)


def is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def create_desktop_shortcut() -> None:
    ps1_script = os.path.join(BASE_DIR, "create_shortcut.ps1")
    if platform.system() == "Windows" and os.path.exists(ps1_script):
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1_script],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                print("[OK] 桌面快捷方式已成功创建。")
        except Exception:
            pass


def launch_browser(port: int) -> None:
    url = f"http://127.0.0.1:{port}"
    log(f"launch_browser invoked for {url}")
    if platform.system() == "Windows":
        browser_paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
        for p in browser_paths:
            if os.path.exists(p):
                try:
                    subprocess.Popen([p, "--new-window", url])
                    return
                except Exception:
                    pass
    webbrowser.open(url)


def open_browser_when_ready(port: int) -> None:
    for _ in range(50):
        time.sleep(0.3)
        if is_port_open(port):
            log(f"Port {port} opened, launching browser...")
            launch_browser(port)
            return
    log(f"Port {port} did not open in time, skip auto browser")


def notify_failure(detail: str) -> None:
    hint = (
        "星空知识大脑启动失败。\n\n"
        f"请查看日志文件：{get_log_file()}\n"
        "常见原因：依赖未安装完整或端口已被占用。\n\n"
        f"{detail[:700]}"
    )
    if platform.system() == "Windows":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, hint, "星空知识大脑启动失败", 0x10)
        except Exception:
            pass
    else:
        print(hint, file=sys.stderr)


def main() -> None:
    log("launcher_service.py main() started")
    if "--create-shortcut" in sys.argv:
        create_desktop_shortcut()
        return
    if "--check-ready" in sys.argv:
        sys.exit(0 if is_port_open(get_port()) else 1)

    port = get_port()
    log(f"Port configured: {port}")

    if is_port_open(port):
        log(f"Port {port} already open, opening browser directly")
        launch_browser(port)
        return

    threading.Thread(target=open_browser_when_ready, args=(port,), daemon=True).start()

    from web_app import app
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        tb = traceback.format_exc()
        log(f"CRASH: {tb}")
        notify_failure(tb)
