"""星空本地知识大脑 · 跨平台桌面启动器（macOS / Windows）。

核心能力：
- 数据与程序目录彻底分离（经由 app_paths.py）。
- 单实例复用：通过数据目录 runtime.json 探测已有健康实例（GET /api/system_info == 200），直接唤起窗口不重复启进程。
- 端口自动顺延：默认端口被其他程序占用时自动顺延至下一个空闲端口（port..port+99）并记录到 runtime.json。
- 独立桌面窗口唤起：优先以 --app=URL 拉起 Chrome / Edge，失败回落系统默认浏览器；支持 --no-browser / STARSKY_NO_GUI=1。
- 原生错误弹窗 + 日志打开，以及 SIGINT / SIGTERM / /api/shutdown 优雅退出与 runtime.json 零残留清理。
"""
from __future__ import annotations

import argparse
import atexit
from contextlib import contextmanager
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

import httpx

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import config_io
from updater import APP_VERSION
from app_paths import ensure_config_exists, get_data_dir, get_log_file, get_runtime_file

# 修复在 Windows pythonw 下 stdout/stderr 为 None 导致第三方库写入崩溃的问题
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")


def is_no_gui() -> bool:
    return (os.environ.get("STARSKY_NO_GUI") or "").strip().lower() in {"1", "true", "yes"}


def log(msg: str) -> None:
    try:
        log_file = get_log_file()
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def get_configured_port() -> int:
    cfg = config_io.load_config(ensure_config_exists())
    return cfg.getint("SYSTEM", "port", fallback=8000)


def is_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if platform.system() == "Windows":
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel = ctypes.windll.kernel32
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = ctypes.c_void_p(kernel.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == 259  # STILL_ACTIVE
                return True
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex((host, port)) == 0:
            return True
    # 再尝试短绑定校验（防止仅监听其他 backlog 或 TIME_WAIT 边界）
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            # 与 asyncio 在 POSIX 的监听策略一致，避免把旧连接 TIME_WAIT 当成在用端口。
            # Windows 上 SO_REUSEADDR 可能允许共享已有监听，保留独占探测。
            if os.name == "posix":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, port))
            return False
        except OSError:
            return True


def pick_available_port(preferred_port: int, max_span: int = 100, host: str = "127.0.0.1") -> int:
    """从 preferred_port 起挑选空闲端口，若被占用则自动顺延。"""
    start = max(1024, min(int(preferred_port), 65535))
    # Exhaust the high end before wrapping to unprivileged ports.
    for offset in range(min(max_span, 65536 - 1024)):
        p = 1024 + (start - 1024 + offset) % (65536 - 1024)
        if not is_port_in_use(p, host=host):
            return p
    raise RuntimeError(f"端口 从 {start} 起尝试 {max_span} 个均被占用，无法启动本地服务。")


class VersionConflict(RuntimeError):
    """同一资料目录已由其他版本占用，禁止并行写入。"""


def probe_healthy_instance(url: str, timeout: float = 1.5, expected_pid: Optional[int] = None) -> bool:
    """检查目标 URL 是否为健康的星空本地知识大脑实例（优先毫秒级 /api/health，兼容旧版 /api/system_info）。"""
    base = url.rstrip("/")
    try:
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            resp = client.get(base + "/api/health")
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("ok") is True and data.get("app") == "starsky-knowledge-brain":
                    if expected_pid is not None:
                        if data.get("pid") != expected_pid:
                            return False
                        if data.get("version") and data["version"] != APP_VERSION:
                            raise VersionConflict(
                                f"另一个版本正在使用此资料目录。请在原窗口点击「停止本地服务」，"
                                f"等待退出后再双击 v{APP_VERSION} 的桌面入口。"
                            )
                    return True
            if resp.status_code == 404:
                resp2 = client.get(base + "/api/system_info")
                if resp2.status_code == 200:
                    data2 = resp2.json()
                    return isinstance(data2, dict) and "ai_model" in data2 and "boundary" in data2
    except VersionConflict:
        raise
    except Exception:
        return False
    return False


def read_runtime_info(runtime_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    rp = runtime_path if runtime_path is not None else get_runtime_file()
    if not rp.exists():
        return None
    try:
        data = json.loads(rp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_runtime_info(pid: int, port: int, url: str, runtime_path: Optional[Path] = None) -> Path:
    rp = runtime_path if runtime_path is not None else get_runtime_file()
    rp.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": int(pid),
        "port": int(port),
        "url": url,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "started_ts": round(time.time(), 3),
    }
    fd, tmp_path = tempfile.mkstemp(prefix=".runtime_", suffix=".json", dir=str(rp.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, rp)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return rp


def cleanup_runtime_info(expected_pid: Optional[int] = None, runtime_path: Optional[Path] = None) -> bool:
    """安全清理 runtime.json；若指定 expected_pid，仅在记录 PID 匹配时删除。"""
    rp = runtime_path if runtime_path is not None else get_runtime_file()
    if not rp.exists():
        return False
    if expected_pid is not None:
        info = read_runtime_info(rp)
        if info and info.get("pid") is not None and int(info["pid"]) != int(expected_pid):
            return False
    try:
        rp.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def find_existing_healthy_instance(runtime_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """检查 runtime.json 中记录的实例是否仍存活且健康；若为陈旧残留则顺手清理。"""
    rp = runtime_path if runtime_path is not None else get_runtime_file()
    info = read_runtime_info(rp)
    if not info:
        return None
    pid = int(info.get("pid") or 0)
    url = str(info.get("url") or "").strip()
    if pid > 0 and url == f"http://127.0.0.1:{info.get('port')}" and is_pid_alive(pid):
        # runtime.json is written before imports and before the socket listens.
        # A second launch during that interval must not steal the workspace.
        for attempt in range(16):
            if probe_healthy_instance(url, timeout=0.6, expected_pid=pid):
                return info
            if not is_pid_alive(pid):
                break
            time.sleep(0.25)
        if is_pid_alive(pid) and (is_port_in_use(int(info["port"])) or
                                  time.time() - info.get("started_ts", 0) < 30):
            raise RuntimeError("已有本地服务仍在启动或忙碌，未重复启动。请稍后重试。")
    # 清理陈旧的 runtime.json
    cleanup_runtime_info(expected_pid=pid if pid > 0 else None, runtime_path=rp)
    return None


def launch_browser(url: str) -> str:
    """优先以独立桌面 App 窗口 (--app=URL) 唤起 Chrome / Edge，失败回落系统默认浏览器。"""
    if is_no_gui():
        log(f"STARSKY_NO_GUI=1, skipping browser launch for {url}")
        return "skipped"

    sys_name = platform.system()
    log(f"launch_browser invoked for {url} on {sys_name}")

    if sys_name == "Darwin":
        for app_name in ("Google Chrome", "Microsoft Edge"):
            if Path(f"/Applications/{app_name}.app").exists():
                try:
                    res = subprocess.run(
                        ["open", "-na", app_name, "--args", f"--app={url}"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    if res.returncode == 0:
                        log(f"Launched {app_name} app window: {url}")
                        return f"mac_{app_name.lower().replace(' ', '_')}_app"
                except Exception as e:
                    log(f"Failed launching {app_name}: {e}")
        try:
            subprocess.Popen(["open", url])
            return "mac_default_open"
        except Exception:
            webbrowser.open(url)
            return "webbrowser"

    if sys_name == "Windows":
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
                    subprocess.Popen([p, f"--app={url}"])
                    log(f"Launched Windows app window via {p}")
                    return "win_app_window"
                except Exception:
                    pass
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return "win_startfile"
        except Exception:
            webbrowser.open(url)
            return "webbrowser"

    webbrowser.open(url)
    return "webbrowser"


def open_browser_when_ready(url: str) -> None:
    for _ in range(60):
        time.sleep(0.25)
        if probe_healthy_instance(url, timeout=0.8):
            log(f"Service ready at {url}, opening window...")
            launch_browser(url)
            return
    log(f"Service at {url} did not become ready in time, skip auto browser")


def notify_failure(detail: str) -> None:
    log_file = get_log_file()
    hint = (
        "星空知识大脑启动失败。\n\n"
        f"请查看日志：{log_file}\n"
        "常见原因：依赖尚未安装完整，或环境异常。\n\n"
        f"{detail[:600]}"
    )
    if is_no_gui():
        print(hint, file=sys.stderr)
        return

    sys_name = platform.system()
    if sys_name == "Darwin":
        safe_msg = hint.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        try:
            subprocess.run(
                [
                    "osascript",
                    "-e",
                    f'display dialog "{safe_msg}" with title "星空本地知识大脑启动失败" buttons {{"查看日志"}} default button 1 with icon stop',
                ],
                timeout=30,
                check=False,
            )
            if log_file.exists():
                subprocess.Popen(["open", str(log_file)])
        except Exception:
            print(hint, file=sys.stderr)
    elif sys_name == "Windows":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, hint, "星空知识大脑启动失败", 0x10)
        except Exception:
            pass
        try:
            if log_file.exists():
                os.startfile(str(log_file))  # type: ignore[attr-defined]
        except Exception:
            pass
    else:
        print(hint, file=sys.stderr)


def create_desktop_shortcut() -> None:
    ps1_script = Path(BASE_DIR) / "scripts" / "create_windows_shortcut.ps1"
    if not ps1_script.exists():
        ps1_script = Path(BASE_DIR) / "create_shortcut.ps1"
    if platform.system() == "Windows" and ps1_script.exists():
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1_script)],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            print("[OK] Windows 桌面快捷方式已创建。")
        else:
            print("[WARN] 快捷方式创建失败：", res.stderr)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="星空本地知识大脑跨平台启动器")
    parser.add_argument("--no-browser", action="store_true", help="仅启动服务，不自动唤起浏览器窗口")
    parser.add_argument("--port", type=int, default=None, help="优先监听端口（默认读取 config.ini）")
    parser.add_argument("--data-dir", type=str, default=None, help="覆盖用户数据目录（等同设置 STARSKY_DATA_DIR）")
    parser.add_argument("--check-ready", action="store_true", help="检查是否已有健康服务在运行（退出码 0/1）")
    parser.add_argument("--create-shortcut", action="store_true", help="仅在 Windows 上创建桌面快捷方式")
    parser.add_argument("--wait-pid", type=int, default=None, help="内部平滑自重启使用：等待旧进程退出并释放端口")
    parser.add_argument(
        "--detach",
        action="store_true",
        help="后台脱离当前会话/FD 启动服务并立即退出（供 macOS .app 避免 LaunchServices 报无响应）",
    )
    parser.add_argument(
        "--foreground",
        action="store_true",
        help="强制前台运行服务（覆盖 --detach，便于调试）",
    )
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    cleaned_argv = [a for a in raw_argv if not str(a).startswith("-psn_")]
    return parser.parse_args(cleaned_argv)


@contextmanager
def _detach_launch_lock() -> Iterator[None]:
    """在 --detach 瞬间交接窗口内串行化重复双击，防止并发拉起双实例。"""
    if fcntl is None:
        yield
        return
    lock_file = None
    try:
        lock_path = get_data_dir() / ".launcher.lock"
        lock_file = open(lock_path, "a+", encoding="utf-8")
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
    except OSError:
        if lock_file is not None:
            try:
                lock_file.close()
            except OSError:
                pass
            lock_file = None
    try:
        yield
    finally:
        if lock_file is not None:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                lock_file.close()
            except OSError:
                pass


_DETACHED_STRIP_ENV_PREFIXES = ("ORCA_", "ANTIGRAVITY_")


def _build_detached_env(base_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """剥离外部编排器/会话监管环境变量，防止宿主会话退出时误杀长期驻留的本地知识大脑服务。"""
    source = os.environ if base_env is None else base_env
    return {
        k: v
        for k, v in source.items()
        if not k.startswith(_DETACHED_STRIP_ENV_PREFIXES)
    }


def spawn_detached_service(args: argparse.Namespace) -> subprocess.Popen:
    """在独立会话与零继承 FD 中启动后台服务进程，确保父启动器可立即退出。"""
    cmd = [sys.executable, str(Path(__file__).resolve())]
    if args.no_browser:
        cmd.append("--no-browser")
    if args.port is not None:
        cmd.extend(["--port", str(int(args.port))])
    if args.data_dir:
        cmd.extend(["--data-dir", str(args.data_dir)])
    if args.wait_pid is not None:
        cmd.extend(["--wait-pid", str(int(args.wait_pid))])

    kwargs: Dict[str, Any] = {
        "cwd": BASE_DIR,
        "env": _build_detached_env(),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if platform.system() == "Windows":
        kwargs["creationflags"] = (
            int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
            | int(getattr(subprocess, "DETACHED_PROCESS", 0))
            | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.data_dir:
        os.environ["STARSKY_DATA_DIR"] = os.path.abspath(os.path.expanduser(args.data_dir))
    if args.no_browser:
        os.environ["STARSKY_NO_GUI"] = "1"

    log("launcher_service.py main() started")

    if args.create_shortcut:
        create_desktop_shortcut()
        return 0

    if args.check_ready:
        existing = find_existing_healthy_instance()
        if existing:
            return 0
        port = args.port or get_configured_port()
        return 0 if probe_healthy_instance(f"http://127.0.0.1:{port}", timeout=0.8) else 1

    if args.wait_pid and args.wait_pid > 0:
        wait_port = args.port if args.port is not None else get_configured_port()
        log(f"Restart handoff: waiting for previous PID {args.wait_pid} and port {wait_port}...")
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if not is_pid_alive(args.wait_pid) and not is_port_in_use(wait_port):
                break
            time.sleep(0.1)

    # 0. macOS .app 脱离模式：复用已有实例或派发独立后台服务进程后立即退出，避免 LaunchServices 报无响应
    if args.detach and not args.foreground:
        existing_url: Optional[str] = None
        child_rc: Optional[int] = None
        with _detach_launch_lock():
            existing = find_existing_healthy_instance()
            if existing:
                existing_url = str(existing["url"])
                log(f"Reusing existing healthy instance at {existing_url} (PID {existing.get('pid')})")
            else:
                child = spawn_detached_service(args)
                log(f"Spawned detached service PID={child.pid}, waiting briefly for handoff...")
                rt_path = get_runtime_file()
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    rc = child.poll()
                    if rc is not None:
                        log(f"Detached service PID={child.pid} exited early with code {rc}")
                        child_rc = int(rc)
                        break
                    info = read_runtime_info(rt_path)
                    if info and int(info.get("pid") or 0) == child.pid:
                        log(f"Detached handoff confirmed for PID={child.pid} on port {info.get('port')}")
                        break
                    time.sleep(0.05)
                else:
                    log(f"Detached service PID={child.pid} still starting in background, exiting launcher cleanly")
        if existing_url is not None:
            if not args.no_browser:
                launch_browser(existing_url)
            return 0
        return 0 if child_rc is None else child_rc

    # 1. 单实例复用检查
    existing = find_existing_healthy_instance()
    if existing:
        url = str(existing["url"])
        log(f"Reusing existing healthy instance at {url} (PID {existing.get('pid')})")
        if not args.no_browser:
            launch_browser(url)
        return 0

    # 2. 端口探测与自动顺延
    preferred = args.port if args.port is not None else get_configured_port()
    port = pick_available_port(preferred)
    url = f"http://127.0.0.1:{port}"
    my_pid = os.getpid()
    write_runtime_info(my_pid, port, url)
    log(f"Assigned port {port} (preferred {preferred}), PID={my_pid}, runtime.json written")

    def _cleanup(*_args):
        cleanup_runtime_info(expected_pid=my_pid)

    atexit.register(_cleanup)

    def _signal_handler(signum, _frame):
        log(f"Received signal {signum}, cleaning up runtime.json...")
        cleanup_runtime_info(expected_pid=my_pid)
        raise SystemExit(0)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _signal_handler)
            except Exception:
                pass

    # 同端口重启由原页面自动刷新。换端口后原页面无法跨端口重新连接。
    if not args.no_browser and not is_no_gui() and (not args.wait_pid or port != preferred):
        threading.Thread(target=open_browser_when_ready, args=(url,), daemon=True).start()

    from web_app import app
    import uvicorn

    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        cleanup_runtime_info(expected_pid=my_pid)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except VersionConflict as exc:
        log(str(exc))
        notify_failure(str(exc))
        raise SystemExit(1)
    except Exception:
        tb = traceback.format_exc()
        log(f"CRASH: {tb}")
        notify_failure(tb)
        raise SystemExit(1)
