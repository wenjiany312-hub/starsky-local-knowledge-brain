"""星空本地知识大脑 · 跨平台环境自检与合规诊断工具 (macOS / Windows / Linux)。

用法：
  python doctor.py
  python doctor.py --json
  python doctor.py --data-dir /tmp/my_sandbox --json
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app_paths
import config_io
import launcher_service
from vector_engine import is_local_embed_model_cached

CORE_IMPORTS = [
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("httpx", "httpx"),
    ("pypdfium2", "pypdfium2"),
    ("pypdf", "pypdf"),
    ("python-docx", "docx"),
    ("python-pptx", "pptx"),
    ("openpyxl", "openpyxl"),
    ("xlrd", "xlrd"),
    ("python-multipart", "multipart"),
    ("numpy", "numpy"),
    ("fastembed", "fastembed"),
    ("onnxruntime", "onnxruntime"),
    ("pillow", "PIL"),
]


def _check_uv() -> Dict[str, Any]:
    uv_bin = shutil.which("uv")
    if not uv_bin:
        for candidate in (
            Path.home() / ".local" / "bin" / "uv",
            Path("/opt/homebrew/bin/uv"),
            Path("/usr/local/bin/uv"),
            Path.home() / ".cargo" / "bin" / "uv.exe",
        ):
            if candidate.exists():
                uv_bin = str(candidate)
                break
    version = ""
    if uv_bin:
        try:
            res = subprocess.run([uv_bin, "--version"], capture_output=True, text=True, timeout=5)
            if res.returncode == 0:
                version = res.stdout.strip()
        except Exception:
            pass
    return {"found": bool(uv_bin), "path": uv_bin or "", "version": version}


def _check_venv() -> Dict[str, Any]:
    venv_dir = APP_DIR / ".venv"
    py_exe = venv_dir / ("Scripts/python.exe" if sys.platform.startswith("win") else "bin/python")
    in_venv = sys.prefix != sys.base_prefix
    return {
        "exists": py_exe.exists(),
        "venv_python": str(py_exe),
        "running_in_venv": in_venv,
        "active_python": sys.executable,
    }


def _check_dependencies() -> Dict[str, Any]:
    ok_list: List[str] = []
    missing: List[str] = []
    for pkg_label, mod_name in CORE_IMPORTS:
        try:
            importlib.import_module(mod_name)
            ok_list.append(pkg_label)
        except Exception:
            missing.append(pkg_label)
    return {
        "ok": len(missing) == 0,
        "installed": ok_list,
        "missing": missing,
    }


def _check_zero_pymupdf() -> Dict[str, Any]:
    has_fitz = importlib.util.find_spec("fitz") is not None
    has_pymupdf = importlib.util.find_spec("pymupdf") is not None
    req_file = APP_DIR / "requirements.txt"
    req_mentions = False
    if req_file.exists():
        txt = req_file.read_text(encoding="utf-8", errors="ignore").lower()
        req_mentions = ("pymupdf" in txt) or ("fitz" in txt)
    compliant = not (has_fitz or has_pymupdf or req_mentions)
    return {
        "compliant": compliant,
        "fitz_installed": has_fitz,
        "pymupdf_installed": has_pymupdf,
        "requirements_mentions_pymupdf": req_mentions,
    }


def _check_data_dir() -> Dict[str, Any]:
    data_dir, mode = app_paths.resolve_data_dir()
    writable = False
    error = ""
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".doctor_probe_", dir=str(data_dir))
        os.close(fd)
        os.unlink(probe)
        writable = True
    except Exception as e:
        error = str(e)

    cfg_exists = (data_dir / "config.ini").exists()
    db_exists = (data_dir / "brain_data" / "index.sqlite").exists()
    return {
        "path": str(data_dir),
        "mode": mode,
        "writable": writable,
        "config_exists": cfg_exists,
        "index_exists": db_exists,
        "error": error,
    }


def _check_port(port_override: int | None = None) -> Dict[str, Any]:
    cfg_path = app_paths.get_data_dir(create=False) / "config.ini"
    cfg = config_io.load_config(cfg_path) if cfg_path.exists() else None
    port = port_override if port_override is not None else (cfg.getint("SYSTEM", "port", fallback=8000) if cfg else 8000)

    runtime_info = launcher_service.read_runtime_info()
    healthy_running = False
    running_url = ""
    if runtime_info and runtime_info.get("url"):
        pid = int(runtime_info.get("pid") or 0)
        if launcher_service.is_pid_alive(pid) and launcher_service.probe_healthy_instance(str(runtime_info["url"]), timeout=0.8):
            healthy_running = True
            running_url = str(runtime_info["url"])

    in_use = launcher_service.is_port_in_use(port)
    suggested = port if not in_use else launcher_service.pick_available_port(port)
    return {
        "configured_port": port,
        "port_available": not in_use,
        "suggested_port": suggested,
        "healthy_instance_running": healthy_running,
        "running_url": running_url,
    }


def run_diagnostics(port_override: int | None = None) -> Dict[str, Any]:
    py_ver = sys.version_info
    py_ok = (3, 11) <= (py_ver.major, py_ver.minor) < (3, 14)
    uv_info = _check_uv()
    venv_info = _check_venv()
    deps_info = _check_dependencies()
    license_info = _check_zero_pymupdf()
    data_info = _check_data_dir()
    model_cached = is_local_embed_model_cached()
    port_info = _check_port(port_override=port_override)

    critical_ok = all(
        [
            py_ok,
            deps_info["ok"],
            license_info["compliant"],
            data_info["writable"],
        ]
    )

    warnings: List[str] = []
    if not uv_info["found"]:
        warnings.append("未检测到 uv（仍可使用 .venv，但安装脚本建议安装 uv）。")
    if not model_cached:
        warnings.append("本地向量模型 BAAI/bge-small-zh-v1.5 尚未缓存（纯本地 SQLite FTS5 直搜可正常使用）。")
    if not port_info["port_available"] and not port_info["healthy_instance_running"]:
        warnings.append(
            f"默认端口 {port_info['configured_port']} 已被占用，启动器将自动顺延至 {port_info['suggested_port']}。"
        )

    return {
        "ok": critical_ok,
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "platform": sys.platform,
        },
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "supported": py_ok,
            "requirement": ">=3.11,<3.14",
        },
        "uv": uv_info,
        "venv": venv_info,
        "dependencies": deps_info,
        "license_compliance": license_info,
        "data_dir": data_info,
        "model_cache": {
            "cached": model_cached,
            "cache_dir": str(app_paths.get_model_cache_dir(create=False)),
        },
        "port": port_info,
        "warnings": warnings,
    }


def _print_human(report: Dict[str, Any]) -> None:
    print("=" * 66)
    print("星空本地知识大脑 · 跨平台环境自检报告 (doctor.py)")
    print("=" * 66)
    os_i = report["os"]
    py_i = report["python"]
    print(f"[系统架构] {os_i['system']} {os_i['release']} ({os_i['machine']})")
    print(f"[Python  ] {'OK' if py_i['supported'] else 'FAIL'}  {py_i['version']} ({py_i['executable']})")
    uv_i = report["uv"]
    print(f"[uv 工具 ] {'OK' if uv_i['found'] else 'WARN'}  {uv_i['version'] or '未检测到'} {uv_i['path']}")
    v_i = report["venv"]
    print(f"[虚拟环境] {'OK' if v_i['exists'] else 'WARN'}  .venv={'存在' if v_i['exists'] else '缺失'} (当前在venv内: {v_i['running_in_venv']})")
    d_i = report["dependencies"]
    print(f"[核心依赖] {'OK' if d_i['ok'] else 'FAIL'}  已就绪 {len(d_i['installed'])}/{len(CORE_IMPORTS)}" + (f"，缺失: {', '.join(d_i['missing'])}" if d_i["missing"] else ""))
    l_i = report["license_compliance"]
    print(f"[合规审计] {'OK' if l_i['compliant'] else 'FAIL'}  零 PyMuPDF/fitz (AGPL-3.0 零引入)")
    dd = report["data_dir"]
    print(f"[数据目录] {'OK' if dd['writable'] else 'FAIL'}  {dd['path']} (模式: {dd['mode']}，可写: {dd['writable']})")
    mc = report["model_cache"]
    print(f"[向量缓存] {'OK' if mc['cached'] else 'INFO'}  {'已缓存' if mc['cached'] else '未缓存（不影响本地关键词直搜）'} ({mc['cache_dir']})")
    pt = report["port"]
    port_msg = (
        f"已有健康实例运行于 {pt['running_url']}"
        if pt["healthy_instance_running"]
        else (f"端口 {pt['configured_port']} 可用" if pt["port_available"] else f"端口 {pt['configured_port']} 被占用，启动将自动顺延至 {pt['suggested_port']}")
    )
    print(f"[端口状态] OK  {port_msg}")
    if report["warnings"]:
        print("-" * 66)
        for w in report["warnings"]:
            print(f"  [提示] {w}")
    print("=" * 66)
    print("总体结论：" + ("环境健康，可以启动！" if report["ok"] else "存在阻塞项，请按上述 FAIL 项修复后重试。"))


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="星空本地知识大脑跨平台自检工具")
    parser.add_argument("--json", action="store_true", help="输出标准 JSON 诊断结果")
    parser.add_argument("--data-dir", type=str, default=None, help="指定待检查的数据目录（覆盖 STARSKY_DATA_DIR）")
    parser.add_argument("--port", type=int, default=None, help="指定待检查的端口")
    args = parser.parse_args(argv)

    if args.data_dir:
        os.environ["STARSKY_DATA_DIR"] = os.path.abspath(os.path.expanduser(args.data_dir))

    report = run_diagnostics(port_override=args.port)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
