"""星空本地知识大脑 · 内置 GitHub 安全检查更新、依赖同步、自动回退与平滑自重启引擎。

安全与数据边界红线：
1. 绝不后台静默联网：所有远端操作仅在用户主动触发 API 时执行；
2. strict_offline = true 时代码层硬拦截一切联网检查与拉取；
3. 绝不触碰用户独立数据目录（StarskyBrain 下的 config.ini / 索引 / 便签）；
4. 仅允许干净工作区执行 git pull --ff-only；有本地未提交改动或非 Git 目录时安全拒绝；
5. 依赖同步失败自动 git reset --hard <before_commit> 回退，绝不把软件更新坏；
6. 严格脱敏远端 URL 与错误日志中的任何 Token / 凭据。
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

APP_VERSION = "0.6.1"  # Version also declared in pyproject.toml
REPO_ROOT = Path(__file__).resolve().parent

_URL_CRED_RE = re.compile(r"(https?://)([^/\s@]+)@", re.IGNORECASE)
_GITHUB_TOKEN_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}\b")


def sanitize_remote_url(raw_url: str) -> str:
    """脱敏远端仓库 URL，彻底剥离 user:token@ 等认证凭据，仅保留可展示的干净地址。"""
    raw = (raw_url or "").strip()
    if not raw:
        return ""

    # SSH 简写形式：git@github.com:owner/repo.git -> https://github.com/owner/repo
    ssh_match = re.match(r"^(?:[^@\s]+@)?([A-Za-z0-9._\-]+):([^\s]+)$", raw)
    if ssh_match and "://" not in raw:
        host, path = ssh_match.group(1), ssh_match.group(2).lstrip("/")
        if path.endswith(".git"):
            path = path[:-4]
        return f"https://{host}/{path}"

    try:
        parsed = urlparse(raw)
        if parsed.scheme in {"http", "https", "ssh", "git"} and parsed.hostname:
            host = parsed.hostname
            if parsed.port:
                host = f"{host}:{parsed.port}"
            path = parsed.path or ""
            if path.endswith(".git"):
                path = path[:-4]
            scheme = "https" if parsed.scheme in {"ssh", "git"} else parsed.scheme
            return urlunparse((scheme, host, path, "", "", ""))
    except Exception:
        pass

    return _URL_CRED_RE.sub(r"\1", raw)


def _redact_git_text(text: str) -> str:
    if not text:
        return ""
    cleaned = _URL_CRED_RE.sub(r"\1***@", text)
    cleaned = _GITHUB_TOKEN_RE.sub("***", cleaned)
    return cleaned.strip()


def _subprocess_creationflags() -> int:
    if platform.system() == "Windows":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


def _run_git(
    args: List[str],
    repo_dir: Path,
    timeout: float = 15.0,
) -> Tuple[int, str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["LC_ALL"] = "C.UTF-8"
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(repo_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_subprocess_creationflags(),
        )
        return res.returncode, (res.stdout or "").strip(), (res.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "未检测到 Git 可执行程序"
    except subprocess.TimeoutExpired:
        return 124, "", f"Git 命令执行超时（>{int(timeout)} 秒），请检查网络连接或代理配置"
    except Exception as e:
        return 1, "", str(e)


def _find_uv_executable() -> Optional[str]:
    found = shutil.which("uv")
    if found:
        return found
    home = Path.home()
    candidates = [
        home / ".local" / "bin" / ("uv.exe" if platform.system() == "Windows" else "uv"),
        home / ".cargo" / "bin" / ("uv.exe" if platform.system() == "Windows" else "uv"),
        Path("/opt/homebrew/bin/uv"),
        Path("/usr/local/bin/uv"),
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def _default_sync_dependencies(repo_dir: Path) -> Tuple[bool, str]:
    """同步 Python 依赖：优先 uv sync --frozen，失败回落 uv sync。"""
    uv_exe = _find_uv_executable()
    if not uv_exe:
        return False, "未找到 uv 命令，无法自动同步依赖"

    for args in (["sync", "--frozen"], ["sync"]):
        try:
            res = subprocess.run(
                [uv_exe, *args],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
                creationflags=_subprocess_creationflags(),
            )
            if res.returncode == 0:
                return True, f"已通过 uv {' '.join(args)} 完成依赖同步"
            last_err = (res.stderr or res.stdout or "").strip()[:300]
        except subprocess.TimeoutExpired:
            last_err = "uv 依赖同步超时（>180 秒）"
        except Exception as e:
            last_err = str(e)
    return False, last_err or "uv sync 执行失败"


def get_version_info(repo_dir: Optional[Path] = None) -> Dict[str, Any]:
    """纯本地读取版本与 Git 仓库状态（绝对不发起任何网络请求）。"""
    target = Path(repo_dir).resolve() if repo_dir is not None else REPO_ROOT
    base: Dict[str, Any] = {
        "app_version": APP_VERSION,
        "repo_dir": str(target),
        "git_available": False,
        "branch": "",
        "commit": "",
        "full_commit": "",
        "commit_time": "",
        "remote_url": "",
        "dirty": False,
        "dirty_files": [],
        "platform": platform.system(),
    }

    if not target.exists():
        return base

    rc, out, _ = _run_git(["rev-parse", "--is-inside-work-tree"], target, timeout=5.0)
    if rc != 0 or out.lower() != "true":
        return base

    base["git_available"] = True
    rc_b, branch, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], target, timeout=5.0)
    if rc_b == 0 and branch != "HEAD":
        base["branch"] = branch

    rc_c, short_commit, _ = _run_git(["rev-parse", "--short", "HEAD"], target, timeout=5.0)
    if rc_c == 0:
        base["commit"] = short_commit

    rc_fc, full_commit, _ = _run_git(["rev-parse", "HEAD"], target, timeout=5.0)
    if rc_fc == 0:
        base["full_commit"] = full_commit

    rc_t, commit_time, _ = _run_git(["log", "-1", "--format=%ci"], target, timeout=5.0)
    if rc_t == 0:
        base["commit_time"] = commit_time

    rc_r, raw_remote, _ = _run_git(["remote", "get-url", "origin"], target, timeout=5.0)
    if rc_r == 0 and raw_remote:
        base["remote_url"] = sanitize_remote_url(raw_remote)

    rc_s, porcelain, _ = _run_git(["status", "--porcelain"], target, timeout=5.0)
    if rc_s == 0 and porcelain:
        lines = [ln for ln in porcelain.splitlines() if ln.strip()]
        base["dirty"] = len(lines) > 0
        base["dirty_files"] = lines[:20]

    return base


def check_for_updates(
    strict_offline: bool = False,
    repo_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """用户主动触发：安全只读 git fetch 并比对远端分支是否有新更新。"""
    target = Path(repo_dir).resolve() if repo_dir is not None else REPO_ROOT
    info = get_version_info(target)

    if strict_offline:
        return {
            **info,
            "ok": False,
            "blocked_offline": True,
            "has_update": False,
            "behind_count": 0,
            "ahead_count": 0,
            "remote_commit": "",
            "commits": [],
            "checked_at": time.time(),
            "message": "已开启严格离线模式，已禁止连网检查更新。如需检查更新，请先在模型高级设置中关闭严格离线开关。",
        }

    if not info["git_available"]:
        return {
            **info,
            "ok": False,
            "blocked_offline": False,
            "has_update": False,
            "behind_count": 0,
            "ahead_count": 0,
            "remote_commit": "",
            "commits": [],
            "checked_at": time.time(),
            "message": "当前目录不是 Git 仓库（例如 ZIP 解压安装包），暂不支持自动检查更新；请前往 GitHub 下载最新版或改用 Git 克隆安装。",
        }

    branch = info["branch"]
    if not branch:
        return {
            **info,
            "ok": False,
            "blocked_offline": False,
            "has_update": False,
            "behind_count": 0,
            "ahead_count": 0,
            "remote_commit": "",
            "commits": [],
            "checked_at": time.time(),
            "message": "当前处于游离 HEAD 状态，请先切回主分支（如 main）后再检查更新。",
        }

    rc_f, _, err_f = _run_git(["fetch", "--quiet", "origin", branch], target, timeout=15.0)
    if rc_f != 0:
        safe_err = _redact_git_text(err_f or "无法连接远端仓库")
        return {
            **info,
            "ok": False,
            "blocked_offline": False,
            "has_update": False,
            "behind_count": 0,
            "ahead_count": 0,
            "remote_commit": "",
            "commits": [],
            "checked_at": time.time(),
            "message": f"检查更新失败：{safe_err}",
        }

    remote_ref = f"origin/{branch}"
    _, remote_short, _ = _run_git(["rev-parse", "--short", remote_ref], target, timeout=5.0)
    _, remote_full, _ = _run_git(["rev-parse", remote_ref], target, timeout=5.0)
    _, behind_raw, _ = _run_git(["rev-list", "--count", f"HEAD..{remote_ref}"], target, timeout=5.0)
    _, ahead_raw, _ = _run_git(["rev-list", "--count", f"{remote_ref}..HEAD"], target, timeout=5.0)

    behind_count = int(behind_raw) if behind_raw.isdigit() else 0
    ahead_count = int(ahead_raw) if ahead_raw.isdigit() else 0

    commits: List[str] = []
    if behind_count > 0:
        _, log_out, _ = _run_git(["log", "--oneline", "-n", "10", f"HEAD..{remote_ref}"], target, timeout=5.0)
        commits = [ln.strip() for ln in log_out.splitlines() if ln.strip()]

    has_update = behind_count > 0
    if has_update:
        msg = f"发现 {behind_count} 个新更新（{info['commit']} → {remote_short}），可一键更新并重启。"
    else:
        msg = f"当前已是最新版本（v{APP_VERSION} · {info['commit']}）。"

    return {
        **info,
        "ok": True,
        "blocked_offline": False,
        "has_update": has_update,
        "behind_count": behind_count,
        "ahead_count": ahead_count,
        "remote_commit": remote_short,
        "remote_full_commit": remote_full,
        "commits": commits,
        "checked_at": time.time(),
        "message": msg,
    }


def apply_update(
    strict_offline: bool = False,
    repo_dir: Optional[Path] = None,
    run_sync: bool = True,
    sync_runner: Optional[Callable[[Path], Tuple[bool, str]]] = None,
) -> Dict[str, Any]:
    """安全快进拉取更新、按需同步依赖、失败自动回退，绝不覆盖本地修改与用户数据。"""
    target = Path(repo_dir).resolve() if repo_dir is not None else REPO_ROOT
    info = get_version_info(target)

    if strict_offline:
        return {
            "ok": False,
            "blocked_offline": True,
            "updated": False,
            "needs_restart": False,
            "before_commit": info.get("commit", ""),
            "after_commit": info.get("commit", ""),
            "commits_applied": [],
            "message": "已开启严格离线模式，已禁止连网拉取更新。",
        }

    if not info["git_available"]:
        return {
            "ok": False,
            "git_available": False,
            "updated": False,
            "needs_restart": False,
            "before_commit": "",
            "after_commit": "",
            "commits_applied": [],
            "message": "当前目录不是 Git 仓库，暂不支持自动更新；请手动下载最新版或改用 Git 安装。",
        }

    if info["dirty"]:
        return {
            "ok": False,
            "dirty": True,
            "dirty_files": info["dirty_files"],
            "updated": False,
            "needs_restart": False,
            "before_commit": info["commit"],
            "after_commit": info["commit"],
            "commits_applied": [],
            "message": "检测到本地存在未提交的代码改动，为避免覆盖您的改动，已安全拦截自动更新。请先提交或清理改动后再试。",
        }

    branch = info["branch"]
    if not branch:
        return {
            "ok": False,
            "updated": False,
            "needs_restart": False,
            "before_commit": info["commit"],
            "after_commit": info["commit"],
            "commits_applied": [],
            "message": "当前处于游离 HEAD 状态，无法自动更新。",
        }

    before_full = info["full_commit"]
    before_short = info["commit"]

    rc_f, _, err_f = _run_git(["fetch", "--quiet", "origin", branch], target, timeout=15.0)
    if rc_f != 0:
        return {
            "ok": False,
            "updated": False,
            "needs_restart": False,
            "before_commit": before_short,
            "after_commit": before_short,
            "commits_applied": [],
            "message": f"拉取远端更新信息失败：{_redact_git_text(err_f or '网络异常')}",
        }

    remote_ref = f"origin/{branch}"
    _, behind_raw, _ = _run_git(["rev-list", "--count", f"HEAD..{remote_ref}"], target, timeout=5.0)
    behind_count = int(behind_raw) if behind_raw.isdigit() else 0
    if behind_count == 0:
        return {
            "ok": True,
            "updated": False,
            "needs_restart": False,
            "before_commit": before_short,
            "after_commit": before_short,
            "commits_applied": [],
            "changed_files": [],
            "post_notes": [],
            "message": f"当前已是最新版本（{before_short}），无需更新。",
        }

    _, log_out, _ = _run_git(["log", "--oneline", "-n", "20", f"HEAD..{remote_ref}"], target, timeout=5.0)
    commits_to_apply = [ln.strip() for ln in log_out.splitlines() if ln.strip()]

    rc_p, _, err_p = _run_git(["pull", "--ff-only", "origin", branch], target, timeout=30.0)
    if rc_p != 0:
        return {
            "ok": False,
            "updated": False,
            "needs_restart": False,
            "before_commit": before_short,
            "after_commit": before_short,
            "commits_applied": [],
            "message": f"快进更新失败（可能存在分支分叉）：{_redact_git_text(err_p or '无法 fast-forward')}",
        }

    _, after_full, _ = _run_git(["rev-parse", "HEAD"], target, timeout=5.0)
    _, after_short, _ = _run_git(["rev-parse", "--short", "HEAD"], target, timeout=5.0)
    _, diff_out, _ = _run_git(["diff", "--name-only", before_full, after_full], target, timeout=10.0)
    changed_files = [ln.strip() for ln in diff_out.splitlines() if ln.strip()]
    changed_set = {f.replace("\\", "/") for f in changed_files}

    post_notes: List[str] = []

    # 依赖变更自动同步；失败则自动回退至 before_commit！
    if run_sync and ({"pyproject.toml", "uv.lock"} & changed_set):
        runner = sync_runner if sync_runner is not None else _default_sync_dependencies
        try:
            sync_ok, sync_msg = runner(target)
        except Exception as e:
            sync_ok, sync_msg = False, str(e)

        if not sync_ok:
            _run_git(["reset", "--hard", before_full], target, timeout=15.0)
            return {
                "ok": False,
                "updated": False,
                "rolled_back": True,
                "needs_restart": False,
                "before_commit": before_short,
                "after_commit": before_short,
                "commits_applied": [],
                "changed_files": changed_files,
                "message": f"依赖同步失败，已自动安全回退至原版本 ({before_short})：{_redact_git_text(sync_msg)}",
            }
        post_notes.append(sync_msg or "已完成依赖同步")

    # 平台快捷方式无声刷新
    sys_name = platform.system()
    if sys_name == "Windows" and ({"scripts/create_windows_shortcut.ps1", "scripts/launch_hidden.vbs"} & changed_set):
        ps1 = target / "scripts" / "create_windows_shortcut.ps1"
        if ps1.is_file():
            try:
                res_sc = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                    cwd=str(target),
                    capture_output=True,
                    text=True,
                    timeout=20,
                    creationflags=_subprocess_creationflags(),
                )
                if res_sc.returncode == 0:
                    post_notes.append("已静默刷新 Windows 桌面快捷方式")
            except Exception:
                pass
    elif sys_name == "Darwin" and ({"scripts/build_macos_app.py", "install-macos.command"} & changed_set):
        post_notes.append("本次更新包含 macOS 启动器脚本优化，如需更新桌面 .app 可在需要时重新运行 install-macos.command")

    return {
        "ok": True,
        "updated": True,
        "rolled_back": False,
        "needs_restart": True,
        "before_commit": before_short,
        "after_commit": after_short,
        "commits_applied": commits_to_apply,
        "changed_files": changed_files,
        "post_notes": post_notes,
        "message": f"更新成功（{before_short} → {after_short}，共应用 {len(commits_to_apply)} 项更新），准备重启生效。",
    }


def schedule_self_restart(
    port: int,
    delay_sec: float = 0.6,
    repo_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """延迟拉起新实例并优雅退出当前进程（Windows 带 CREATE_NO_WINDOW 绝不弹黑框）。"""
    target = Path(repo_dir).resolve() if repo_dir is not None else REPO_ROOT
    if os.environ.get("STARSKY_DISABLE_SHUTDOWN") == "1":
        return {
            "ok": True,
            "restarting": True,
            "simulated": True,
            "port": int(port),
            "message": "测试模式下已模拟平滑自重启",
        }

    launcher = target / "launcher_service.py"
    current_pid = os.getpid()

    def _restart_worker() -> None:
        time.sleep(max(0.2, float(delay_sec)))
        cmd = [
            sys.executable,
            str(launcher),
            "--port",
            str(int(port)),
            "--wait-pid",
            str(current_pid),
        ]
        try:
            if platform.system() == "Windows":
                flags = (
                    int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    | int(getattr(subprocess, "DETACHED_PROCESS", 0))
                    | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
                )
                subprocess.Popen(
                    cmd,
                    cwd=str(target),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                    close_fds=True,
                )
            else:
                subprocess.Popen(
                    cmd,
                    cwd=str(target),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
        except Exception:
            return

        try:
            import launcher_service

            launcher_service.cleanup_runtime_info(expected_pid=current_pid)
        except Exception:
            pass

        time.sleep(0.15)
        try:
            os.kill(current_pid, signal.SIGTERM)
        except Exception:
            os._exit(0)

    threading.Thread(target=_restart_worker, daemon=True).start()
    return {
        "ok": True,
        "restarting": True,
        "simulated": False,
        "port": int(port),
        "message": "正在重启服务并加载新版本...",
    }
