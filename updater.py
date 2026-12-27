"""星空本地知识大脑 · 内置 GitHub 安全检查更新、依赖同步、自动回退与平滑自重启引擎。

安全与数据边界红线：
1. 绝不后台静默联网：所有远端操作仅在用户主动触发 API 时执行；
2. strict_offline = true 时代码层硬拦截一切联网检查与拉取；
3. 绝不触碰用户独立数据目录（StarskyBrain 下的 config.ini / 索引 / 便签）；
4. 仅允许干净工作区执行严格快进合并（git fetch + 本地 git merge --ff-only）；有本地未提交改动、分支分叉或非 Git 目录时安全拒绝；
5. 依赖同步失败在分支和工作区仍可安全回退时执行 git reset --keep；
6. 严格脱敏远端 URL 与错误日志中的任何 Token / 凭据，绝不绕过 TLS 校验或修改系统 Git 配置。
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
from functools import wraps

APP_VERSION = "0.7.2"  # Version also declared in pyproject.toml
REPO_ROOT = Path(__file__).resolve().parent

_URL_CRED_RE = re.compile(r"(https?://)([^/\s@]+)@", re.IGNORECASE)
_GITHUB_TOKEN_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}\b")
_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
_REPO = "wenjiany312-hub/starsky-local-knowledge-brain"
_ALLOWED_ORIGINS = {
    prefix + _REPO + suffix
    for prefix in ("https://github.com/", "git@github.com:", "ssh://git@github.com/")
    for suffix in ("", ".git")
}
_UPDATE_LOCK = threading.Lock()


def _serialized(func):
    @wraps(func)
    def guarded(*args, **kwargs):
        with _UPDATE_LOCK:
            return func(*args, **kwargs)
    return guarded


FETCH_CACHE_TTL_SEC = 300.0
_FETCH_CACHE_LOCK = threading.Lock()
_VERIFIED_FETCH_CACHE: Dict[Tuple[str, str, str], Dict[str, Any]] = {}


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
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_NO_LAZY_FETCH"] = "1"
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
    """同步 Python 依赖：优先离线冻结同步（零额外联网），按需回落 uv sync --frozen。"""
    uv_exe = _find_uv_executable()
    if not uv_exe:
        return False, "未找到 uv 命令，无法自动同步依赖"

    last_err = ""
    for args in (["sync", "--frozen", "--offline"], ["sync", "--frozen"]):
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


def _verify_origin_remote(repo_dir: Path) -> Tuple[bool, str, str, str]:
    """验证 origin 远端配置合法性，返回 (ok, raw_url, safe_url, err_message)。"""
    rc, raw, _ = _run_git(["remote", "get-url", "--all", "origin"], repo_dir)
    status, configured, _ = _run_git(["config", "--get-all", "remote.origin.url"], repo_dir)
    if rc or status or raw != configured or raw not in _ALLOWED_ORIGINS:
        return False, "", "", "origin 必须指向官方 GitHub 仓库，请检查来源。"
    return True, raw, sanitize_remote_url(raw), ""


def _classify_git_error(err_text: str, returncode: int, phase: str) -> Tuple[str, str]:
    """区分网络/TLS/认证/超时错误与真正的分支分叉或本地脏工作区错误，杜绝误报。"""
    low = (err_text or "").lower()

    if phase == "fetch":
        if returncode == 124 or "超时" in err_text or "timed out" in low or "operation timed out" in low:
            return "timeout", "连接远端仓库超时（非分支分叉，未修改本地版本；请检查网络或代理后重试）"
        if any(
            token in low
            for token in (
                "schannel",
                "ssl/tls",
                "ssl certificate",
                "tls",
                "handshake",
                "gnutls",
                "openssl",
                "certificate verify failed",
                "sec_e_",
                "ssl connect error",
            )
        ):
            return (
                "tls",
                "连接远端仓库失败（TLS/SSL 握手异常，非分支分叉，未修改本地版本；请检查网络或代理后重试，请勿关闭 TLS 校验）",
            )
        if any(
            token in low
            for token in (
                "authentication failed",
                "could not read username",
                "permission denied",
                "repository not found",
                "returned error: 401",
                "returned error: 403",
                "terminal prompts disabled",
            )
        ):
            return "auth", "远端仓库认证或权限校验失败（未修改本地版本）"
        if any(
            token in low
            for token in (
                "unable to access",
                "could not resolve host",
                "failed to connect",
                "connection reset",
                "connection refused",
                "connection aborted",
                "network is unreachable",
                "recv failure",
                "early eof",
                "rpc failed",
                "proxy",
                "empty reply from server",
                "cannot resolve",
                "does not appear to be a git repository",
            )
        ):
            return "network", "连接远端仓库失败（网络或代理瞬断，非分支分叉，未修改本地版本；请稍后重试）"
        return "fetch_failed", "拉取远端更新失败（未修改本地版本）"

    # phase == "merge"（纯本地快进合并，不触发联网）
    if any(token in low for token in ("not possible to fast-forward", "diverging", "non-fast-forward")):
        return "diverged", "本地分支与远端已分叉，无法安全快进更新"
    if any(
        token in low
        for token in (
            "would be overwritten by merge",
            "local changes",
            "untracked working tree files",
        )
    ):
        return "dirty", "本地存在未提交改动或冲突文件，已安全拦截更新"
    return "merge_failed", "本地快进合并失败（未完成更新）"


def _record_verified_fetch(
    repo_dir: Path,
    raw_origin_url: str,
    branch: str,
    remote_full: str,
    base_head: str,
) -> None:
    if not remote_full or not _FULL_SHA_RE.match(remote_full):
        return
    if not base_head or not _FULL_SHA_RE.match(base_head):
        return
    key = (str(repo_dir.resolve()), raw_origin_url, branch)
    with _FETCH_CACHE_LOCK:
        _VERIFIED_FETCH_CACHE[key] = {
            "commit": remote_full,
            "base_head": base_head,
            "fetched_at": time.monotonic(),
        }


def _invalidate_verified_fetch(repo_dir: Path, branch: Optional[str] = None) -> None:
    resolved = str(repo_dir.resolve())
    with _FETCH_CACHE_LOCK:
        for key in list(_VERIFIED_FETCH_CACHE.keys()):
            if key[0] == resolved and (branch is None or key[2] == branch):
                _VERIFIED_FETCH_CACHE.pop(key, None)


def _get_verified_cached_commit(
    repo_dir: Path,
    raw_origin_url: str,
    branch: str,
    before_full: str,
    expected_commit: Optional[str] = None,
) -> Optional[str]:
    """若同会话刚通过 TLS 校验拉取到尚未应用的远端提交，复核本地 refs/remotes/origin/<branch> 后复用，避免重复拉取。"""
    key = (str(repo_dir.resolve()), raw_origin_url, branch)
    with _FETCH_CACHE_LOCK:
        entry = _VERIFIED_FETCH_CACHE.get(key)
    if not entry:
        return None

    age = time.monotonic() - float(entry.get("fetched_at", 0.0))
    if age < 0 or age > FETCH_CACHE_TTL_SEC:
        _invalidate_verified_fetch(repo_dir, branch)
        return None

    cached_commit = str(entry.get("commit") or "").strip()
    base_head = str(entry.get("base_head") or "").strip()
    if not cached_commit or not _FULL_SHA_RE.match(cached_commit):
        return None
    if not base_head or base_head != before_full:
        # HEAD 已较检查更新时发生变化，必须重新向远端校验
        return None
    if cached_commit == before_full:
        # 本地已同步到该缓存提交，后续调用必须重新 fetch 检查是否有更新提交
        return None
    if expected_commit:
        exp = expected_commit.strip().lower()
        if exp != cached_commit:
            return None

    remote_ref = f"refs/remotes/origin/{branch}"
    rc_ref, current_ref, _ = _run_git(["rev-parse", "--verify", remote_ref], repo_dir, timeout=5.0)
    if rc_ref != 0 or current_ref.strip() != cached_commit:
        return None

    rc_t, obj_type, _ = _run_git(["cat-file", "-t", remote_ref], repo_dir, timeout=5.0)
    if rc_t != 0 or obj_type.strip() != "commit":
        return None

    return cached_commit


def _fetch_origin_branch(
    repo_dir: Path,
    branch: str,
    raw_origin_url: str,
    max_retries: int = 1,
    retry_delay: float = 0.6,
) -> Tuple[bool, str, str, str, int]:
    """安全拉取 origin/<branch>（严格保留 TLS 校验，仅对瞬断重试一次），返回 (ok, remote_full, error_type, err_msg, attempts)。"""
    attempts = 0
    last_err_type = "fetch_failed"
    last_msg = ""

    while attempts <= max_retries:
        attempts += 1
        rc_f, _, err_f = _run_git(["fetch", "--quiet", "--no-tags", "origin", f"refs/heads/{branch}:refs/remotes/origin/{branch}"], repo_dir, timeout=15.0)
        if rc_f == 0:
            remote_ref = f"refs/remotes/origin/{branch}"
            rc_r, remote_full, err_r = _run_git(["rev-parse", "--verify", remote_ref], repo_dir, timeout=5.0)
            if rc_r != 0 or not _FULL_SHA_RE.match(remote_full.strip()):
                safe_err = _redact_git_text(err_r or f"未能解析远端跟踪分支 {remote_ref}")
                return False, "", "remote_ref_missing", f"远端分支引用校验失败：{safe_err}", attempts
            remote_full = remote_full.strip()

            rc_t, obj_type, _ = _run_git(["cat-file", "-t", remote_ref], repo_dir, timeout=5.0)
            if rc_t != 0 or obj_type.strip() != "commit":
                return False, "", "remote_ref_invalid", "远端跟踪分支指向的对象不是有效提交，已安全拦截。", attempts

            rc_fh, fetch_head, _ = _run_git(["rev-parse", "--verify", "FETCH_HEAD"], repo_dir, timeout=5.0)
            if rc_fh or fetch_head != remote_full:
                return (
                    False,
                    "",
                    "remote_ref_mismatch",
                    "远端跟踪分支未能同步到本次拉取结果（origin refspec 异常），已安全拦截。",
                    attempts,
                )

            return True, remote_full, "", "", attempts

        err_type, prefix = _classify_git_error(err_f or "", rc_f, phase="fetch")
        safe_err = _redact_git_text(err_f or "无法连接远端仓库")
        last_err_type = err_type
        last_msg = f"{prefix}：{safe_err}"

        if err_type in {"tls", "network"} and attempts <= max_retries:
            if retry_delay > 0:
                time.sleep(retry_delay)
            continue
        break

    return False, "", last_err_type, last_msg, attempts


def _inspect_branch_relation(repo_dir: Path, remote_ref: str) -> Tuple[int, int, bool]:
    """纯本地比对 HEAD 与 remote_ref 的领先/落后提交数及严格祖先关系。"""
    _, behind_raw, _ = _run_git(["rev-list", "--count", f"HEAD..{remote_ref}"], repo_dir, timeout=5.0)
    _, ahead_raw, _ = _run_git(["rev-list", "--count", f"{remote_ref}..HEAD"], repo_dir, timeout=5.0)
    behind_count = int(behind_raw) if behind_raw.isdigit() else 0
    ahead_count = int(ahead_raw) if ahead_raw.isdigit() else 0
    rc_anc, _, _ = _run_git(["merge-base", "--is-ancestor", "HEAD", remote_ref], repo_dir, timeout=5.0)
    is_ancestor = rc_anc == 0
    return behind_count, ahead_count, is_ancestor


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

    rc, out, _ = _run_git(["rev-parse", "--show-toplevel"], target, timeout=5.0)
    if rc != 0 or not out or Path(out).resolve() != target:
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

    rc_s, porcelain, _ = _run_git(["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], target, timeout=5.0)
    base["dirty"] = rc_s != 0
    if rc_s == 0 and porcelain:
        lines = [ln for ln in porcelain.splitlines() if ln.strip()]
        base["dirty"] = len(lines) > 0
        base["dirty_files"] = lines[:20]

    return base


@_serialized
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
            "error_type": "offline",
            "has_update": False,
            "can_fast_forward": False,
            "diverged": False,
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
            "error_type": "not_git",
            "has_update": False,
            "can_fast_forward": False,
            "diverged": False,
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
            "error_type": "detached_head",
            "has_update": False,
            "can_fast_forward": False,
            "diverged": False,
            "behind_count": 0,
            "ahead_count": 0,
            "remote_commit": "",
            "commits": [],
            "checked_at": time.time(),
            "message": "当前处于游离 HEAD 状态，请先切回主分支（如 main）后再检查更新。",
        }

    if branch != "main" or not _FULL_SHA_RE.fullmatch(info["full_commit"]):
        return {**info, "ok": False, "updated": False, "has_update": False,
                "error_type": "branch_invalid", "message": "仅支持在 main 分支检查和应用更新。"}

    origin_ok, raw_origin_url, _, origin_err = _verify_origin_remote(target)
    if not origin_ok:
        return {
            **info,
            "ok": False,
            "blocked_offline": False,
            "error_type": "remote_invalid",
            "has_update": False,
            "can_fast_forward": False,
            "diverged": False,
            "behind_count": 0,
            "ahead_count": 0,
            "remote_commit": "",
            "commits": [],
            "checked_at": time.time(),
            "message": origin_err,
        }

    fetch_ok, remote_full, err_type, err_msg, attempts = _fetch_origin_branch(target, branch, raw_origin_url)
    if not fetch_ok:
        return {
            **info,
            "ok": False,
            "blocked_offline": False,
            "error_type": err_type,
            "fetch_attempts": attempts,
            "has_update": False,
            "can_fast_forward": False,
            "diverged": False,
            "behind_count": 0,
            "ahead_count": 0,
            "remote_commit": "",
            "commits": [],
            "checked_at": time.time(),
            "message": f"检查更新失败：{err_msg}",
        }

    remote_ref = remote_full
    _, remote_short, _ = _run_git(["rev-parse", "--short", remote_ref], target, timeout=5.0)
    behind_count, ahead_count, is_ancestor = _inspect_branch_relation(target, remote_ref)

    commits: List[str] = []
    if behind_count > 0:
        _, log_out, _ = _run_git(["log", "--oneline", "-n", "10", f"HEAD..{remote_ref}"], target, timeout=5.0)
        commits = [ln.strip() for ln in log_out.splitlines() if ln.strip()]

    has_update = behind_count > 0
    diverged = has_update and (ahead_count > 0 or not is_ancestor)
    can_fast_forward = has_update and not diverged

    if can_fast_forward and not info["dirty"]:
        _record_verified_fetch(target, raw_origin_url, branch, remote_full, info["full_commit"])
    else:
        _invalidate_verified_fetch(target, branch)

    if diverged:
        msg = (
            f"发现 {behind_count} 个远端更新（{remote_short}），但本地分支同时领先 {ahead_count} 个提交"
            "（存在分支分叉），无法直接快进更新。"
        )
    elif has_update and info["dirty"]:
        msg = "发现更新，请先处理本地改动并重新检查。"
    elif has_update:
        msg = f"发现 {behind_count} 个新更新（{info['commit']} → {remote_short}），可一键更新并重启。"
    else:
        msg = f"当前已是最新版本（v{APP_VERSION} · {info['commit']}）。"

    return {
        **info,
        "ok": True,
        "blocked_offline": False,
        "error_type": "",
        "fetch_attempts": attempts,
        "has_update": has_update,
        "can_fast_forward": can_fast_forward,
        "diverged": diverged,
        "behind_count": behind_count,
        "ahead_count": ahead_count,
        "remote_commit": remote_short,
        "remote_full_commit": remote_full,
        "commits": commits,
        "checked_at": time.time(),
        "message": msg,
    }


@_serialized
def apply_update(
    strict_offline: bool = False,
    repo_dir: Optional[Path] = None,
    run_sync: bool = True,
    sync_runner: Optional[Callable[[Path], Tuple[bool, str]]] = None,
    expected_commit: Optional[str] = None,
) -> Dict[str, Any]:
    """安全快进更新（优先复用刚校验的远端提交，本地 git merge --ff-only 零重复拉取）、按需同步依赖、失败自动回退。"""
    target = Path(repo_dir).resolve() if repo_dir is not None else REPO_ROOT
    info = get_version_info(target)

    if strict_offline:
        return {
            "ok": False,
            "blocked_offline": True,
            "error_type": "offline",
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
            "error_type": "not_git",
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
            "error_type": "dirty",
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
            "error_type": "detached_head",
            "updated": False,
            "needs_restart": False,
            "before_commit": info["commit"],
            "after_commit": info["commit"],
            "commits_applied": [],
            "message": "当前处于游离 HEAD 状态，无法自动更新。",
        }

    before_full = info["full_commit"]
    before_short = info["commit"]

    if branch != "main" or not _FULL_SHA_RE.fullmatch(info["full_commit"]):
        return {**info, "ok": False, "updated": False, "has_update": False,
                "error_type": "branch_invalid", "message": "仅支持在 main 分支检查和应用更新。"}

    origin_ok, raw_origin_url, _, origin_err = _verify_origin_remote(target)
    if not origin_ok:
        return {
            "ok": False,
            "error_type": "remote_invalid",
            "updated": False,
            "needs_restart": False,
            "before_commit": before_short,
            "after_commit": before_short,
            "commits_applied": [],
            "message": origin_err,
        }

    cached_full = _get_verified_cached_commit(
        target,
        raw_origin_url=raw_origin_url,
        branch=branch,
        before_full=before_full,
        expected_commit=expected_commit,
    )
    used_cached_fetch = cached_full is not None
    fetch_attempts = 0

    if used_cached_fetch:
        target_full = str(cached_full)
    else:
        fetch_ok, target_full, err_type, err_msg, fetch_attempts = _fetch_origin_branch(
            target,
            branch=branch,
            raw_origin_url=raw_origin_url,
        )
        if not fetch_ok:
            return {
                "ok": False,
                "error_type": err_type,
                "fetch_attempts": fetch_attempts,
                "used_cached_fetch": False,
                "updated": False,
                "needs_restart": False,
                "before_commit": before_short,
                "after_commit": before_short,
                "commits_applied": [],
                "message": err_msg,
            }

    if expected_commit is not None and expected_commit != target_full:
        _invalidate_verified_fetch(target, branch)
        return {"ok": False, "updated": False, "error_type": "commit_mismatch",
                "message": "目标提交已变化或不完整，请重新检查更新。"}
    remote_ref = target_full
    behind_count, ahead_count, is_ancestor = _inspect_branch_relation(target, remote_ref)
    if behind_count == 0:
        _invalidate_verified_fetch(target, branch)
        return {
            "ok": True,
            "error_type": "",
            "used_cached_fetch": used_cached_fetch,
            "fetch_attempts": fetch_attempts,
            "updated": False,
            "needs_restart": False,
            "before_commit": before_short,
            "after_commit": before_short,
            "commits_applied": [],
            "changed_files": [],
            "post_notes": [],
            "message": f"当前已是最新版本（{before_short}），无需更新。",
        }

    if ahead_count > 0 or not is_ancestor:
        _invalidate_verified_fetch(target, branch)
        return {
            "ok": False,
            "error_type": "diverged",
            "diverged": True,
            "ahead_count": ahead_count,
            "behind_count": behind_count,
            "used_cached_fetch": used_cached_fetch,
            "fetch_attempts": fetch_attempts,
            "updated": False,
            "needs_restart": False,
            "before_commit": before_short,
            "after_commit": before_short,
            "commits_applied": [],
            "message": (
                f"本地分支与远端存在分叉（本地领先 {ahead_count} 个提交、落后 {behind_count} 个提交），"
                "无法执行安全快进更新；请先核对或清理本地提交后再试。"
            ),
        }

    _, log_out, _ = _run_git(["log", "--oneline", "-n", "20", f"HEAD..{remote_ref}"], target, timeout=5.0)
    commits_to_apply = [ln.strip() for ln in log_out.splitlines() if ln.strip()]

    # 纯本地严格快进合并：绝不再次联网（避免 git pull 触发二次 TLS/网络失败）
    latest = get_version_info(target)
    rc, ref, _ = _run_git(["rev-parse", "--verify", "refs/remotes/origin/main"], target)
    if (rc or ref != target_full or latest["dirty"] or latest["branch"] != branch
            or latest["full_commit"] != before_full or _verify_origin_remote(target)[1] != raw_origin_url):
        _invalidate_verified_fetch(target, branch)
        return {"ok": False, "updated": False, "error_type": "state_changed",
                "message": "安装目录、来源或提交状态发生变化，请重新检查更新。"}
    rc_m, _, err_m = _run_git(["merge", "--ff-only", "--no-overwrite-ignore", remote_ref], target, timeout=30.0)
    if rc_m != 0:
        err_type, prefix = _classify_git_error(err_m or "", rc_m, phase="merge")
        return {
            "ok": False,
            "error_type": err_type,
            "diverged": err_type == "diverged",
            "dirty": err_type == "dirty",
            "used_cached_fetch": used_cached_fetch,
            "fetch_attempts": fetch_attempts,
            "updated": False,
            "needs_restart": False,
            "before_commit": before_short,
            "after_commit": before_short,
            "commits_applied": [],
            "message": f"{prefix}：{_redact_git_text(err_m or '无法 fast-forward')}",
        }

    _invalidate_verified_fetch(target, branch)

    _, after_full, _ = _run_git(["rev-parse", "HEAD"], target, timeout=5.0)
    _, after_short, _ = _run_git(["rev-parse", "--short", "HEAD"], target, timeout=5.0)
    if target_full and after_full.strip() != target_full:
        return {"ok": False, "error_type": "commit_mismatch", "rolled_back": False,
                "updated": False, "needs_restart": False, "before_commit": before_short,
                "after_commit": after_short, "commits_applied": [],
                "message": "合并后提交校验不一致，请检查本地状态，未强制覆盖。"}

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
            current = get_version_info(target)
            rolled_back = False
            if current["branch"] == branch and current["full_commit"] == target_full and not current["dirty"]:
                rc, _, _ = _run_git(["reset", "--keep", before_full], target, timeout=15.0)
                current = get_version_info(target)
                rolled_back = (not rc and current["full_commit"] == before_full and not current["dirty"]
                               and current["branch"] == branch)
            rollback_msg = "代码已回退至原版本" if rolled_back else "未能安全回退，请检查安装目录"
            if rolled_back and sync_runner is None and not _default_sync_dependencies(target)[0]:
                rollback_msg += "，原依赖恢复失败，请检查环境"
            return {
                "ok": False,
                "error_type": "sync_failed",
                "updated": False,
                "rolled_back": rolled_back,
                "needs_restart": False,
                "before_commit": before_short,
                "after_commit": current["commit"],
                "commits_applied": [],
                "changed_files": changed_files,
                "message": f"依赖同步失败，{rollback_msg}：{_redact_git_text(sync_msg)}",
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
        "error_type": "",
        "used_cached_fetch": used_cached_fetch,
        "fetch_attempts": fetch_attempts,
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
