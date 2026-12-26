"""
星空本地知识大脑 · 静默启动器与桌面快捷方式生成器 (V2 增强版)
"""
import os
import sys
import time
import socket
import webbrowser
import configparser
import subprocess
import threading
import traceback

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.ini")
LOG_FILE = os.path.join(BASE_DIR, "launcher_debug.log")

# 修复在 pythonw 下 stdout/stderr 为 None 导致第三方库写入崩溃的问题
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass

def get_port():
    cfg = configparser.ConfigParser()
    if os.path.exists(CONFIG_FILE):
        cfg.read(CONFIG_FILE, encoding="utf-8-sig")
    return cfg.getint("SYSTEM", "port", fallback=8000)

def is_port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0

def find_pythonw_executable():
    venv_pyw = os.path.join(BASE_DIR, ".venv", "Scripts", "pythonw.exe")
    if os.path.exists(venv_pyw):
        return venv_pyw
    
    py_exe = sys.executable
    if py_exe.lower().endswith("python.exe"):
        candidate = py_exe[:-10] + "pythonw.exe"
        if os.path.exists(candidate):
            return candidate
    elif py_exe.lower().endswith("pythonw.exe"):
        return py_exe
    
    import shutil
    p = shutil.which("pythonw")
    if p and os.path.exists(p):
        return p
    return py_exe

def create_desktop_shortcut():
    ps1_script = os.path.join(BASE_DIR, "create_shortcut.ps1")
    if os.path.exists(ps1_script):
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1_script], capture_output=True, text=True)
            if res.returncode == 0:
                print("✅ 桌面快捷方式已成功创建！")
                return
        except Exception:
            pass

def launch_browser(port):
    url = f"http://localhost:{port}"
    log(f"launch_browser invoked for {url}")
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")
    ]
    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    ]
    for p in chrome_paths:
        if os.path.exists(p):
            try:
                subprocess.Popen([p, "--new-window", url])
                log(f"Launched Chrome new window successfully: {p}")
                return
            except Exception:
                pass
    for p in edge_paths:
        if os.path.exists(p):
            try:
                subprocess.Popen([p, "--new-window", url])
                log(f"Launched Edge new window successfully: {p}")
                return
            except Exception:
                pass
    try:
        subprocess.run(f'start "" "{url}"', shell=True)
    except Exception:
        webbrowser.open(url)

def open_browser_when_ready(port):
    for _ in range(50):
        time.sleep(0.4)
        if is_port_open(port):
            log(f"Port {port} opened, launching browser...")
            launch_browser(port)
            return
    log(f"Port {port} did not open in time, skip auto browser")

def notify_failure(detail):
    hint = (
        "星空知识大脑启动失败。\n\n"
        "请查看同目录下的 launcher_debug.log。\n"
        "常见原因：还没运行【1-一键安装环境】、依赖没装全、端口被占用。\n\n"
        f"{detail[:700]}"
    )
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, hint, "星空知识大脑启动失败", 0x10)
    except Exception:
        pass
    try:
        if os.path.exists(LOG_FILE):
            os.startfile(LOG_FILE)
    except Exception:
        pass

def main():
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

    log("Starting browser thread...")
    threading.Thread(target=open_browser_when_ready, args=(port,), daemon=True).start()

    log("Importing app and starting uvicorn...")
    sys.path.insert(0, BASE_DIR)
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
