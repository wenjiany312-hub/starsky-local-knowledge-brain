"""星空本地知识大脑 · Web 知识检索、便签沉淀与可控 AI 整理服务。"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse

import config_io
import exporter
import indexer
import model_adapter
import notes_store
import security_utils
import updater
from app_paths import (
    APP_DIR,
    ensure_config_exists,
    get_config_file,
    get_data_dir,
    get_db_file,
    get_docs_file,
    get_history_file,
    get_notes_file,
    get_upload_dir,
)
from vector_engine import KnowledgeEngine

app = FastAPI(title="星空本地知识大脑")
engine = KnowledgeEngine(auto_load=False)

INDEX_HTML_PATH = APP_DIR / "index.html"
MARKED_JS_PATH = APP_DIR / "marked.min.js"
SANITIZER_JS_PATH = APP_DIR / "sanitizer.js"

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="16" fill="#1F2937"/>'
    '<circle cx="32" cy="32" r="18" fill="none" stroke="#93C5FD" stroke-width="2.5" stroke-dasharray="4 4"/>'
    '<path d="M32 14 L36.5 27.5 L50 32 L36.5 36.5 L32 50 L27.5 36.5 L14 32 L27.5 27.5 Z" fill="#60A5FA"/>'
    '<circle cx="32" cy="32" r="4" fill="#F8FAFC"/>'
    "</svg>"
)

# 扫描状态管理
_is_indexing = False
_scan_lock = threading.Lock()
_scan_cancel_event = threading.Event()
_scan_progress: Dict[str, Any] = {
    "status": "idle",
    "percent": 0,
    "message": "就绪",
    "data": {},
}
_last_scan_report: Dict[str, Any] = {}
_scan_logs: List[str] = []


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".json_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _on_scan_progress(status: str, percent: int, msg: str, data: Dict[str, Any] | None = None) -> None:
    global _scan_progress, _scan_logs, _last_scan_report
    payload = data or {}
    if isinstance(payload.get("scan_report"), dict):
        _last_scan_report = payload["scan_report"]
    _scan_progress = {
        "status": status,
        "percent": percent,
        "message": msg,
        "data": payload,
    }
    t_str = time.strftime("%H:%M:%S")
    _scan_logs.append(f"[{t_str}] {msg}")
    if len(_scan_logs) > 120:
        _scan_logs = _scan_logs[-120:]


def _bg_scan_worker(retry_files: List[str] | None = None) -> None:
    global _is_indexing
    try:
        _on_scan_progress("start", 5, "正在启动增量文档扫描与建库线程...")
        success, msg = indexer.build_index(
            _on_scan_progress,
            cancel_event=_scan_cancel_event,
            retry_files=retry_files,
        )
        if success or _scan_progress.get("status") == "cancelled" or _scan_cancel_event.is_set():
            try:
                engine.load()
            except Exception:
                pass
            if not success and _scan_progress.get("status") != "cancelled":
                _on_scan_progress("cancelled", int(_scan_progress.get("percent") or 0), msg, _scan_progress.get("data"))
        else:
            if _scan_progress.get("status") != "error":
                _on_scan_progress("error", 0, msg, _scan_progress.get("data"))
    except Exception as e:
        _on_scan_progress("error", 0, f"扫描建库异常：{e}")
    finally:
        _is_indexing = False


def _content_disposition(filename: str) -> str:
    ascii_fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in filename) or "export"
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(filename)}"


@app.get("/favicon.ico")
def get_favicon():
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")


@app.get("/marked.min.js")
def get_marked_js():
    if MARKED_JS_PATH.exists():
        return FileResponse(str(MARKED_JS_PATH), media_type="application/javascript")
    fallback = (
        "window.marked=window.marked||{parse:function(t){"
        "return String(t||'').replace(/&/g,'&amp;').replace(/</g,'&lt;')"
        ".replace(/>/g,'&gt;').replace(/\\n/g,'<br>');}};"
    )
    return Response(content=fallback, media_type="application/javascript")


@app.get("/sanitizer.js")
def get_sanitizer_js():
    if SANITIZER_JS_PATH.exists():
        return FileResponse(str(SANITIZER_JS_PATH), media_type="application/javascript")
    raise HTTPException(status_code=404, detail="sanitizer.js not found")


@app.get("/", response_class=HTMLResponse)
def index():
    if INDEX_HTML_PATH.exists():
        content = INDEX_HTML_PATH.read_text(encoding="utf-8")
        return HTMLResponse(
            content=content,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
    return HTMLResponse("<h1>index.html not found</h1>", status_code=404)


@app.get("/api/health")
def health_api():
    """零磁盘/零数据库极速健康探测，确保十万级索引下桌面启动器也能在毫秒级拉起窗口。"""
    return {
        "ok": True,
        "app": "starsky-knowledge-brain",
        "pid": os.getpid(),
        "is_indexing": _is_indexing,
    }


_SYS_SOURCE_CACHE: Dict[str, Any] = {"key": None, "counts": {}}
_CATALOG_CACHE: Dict[str, Any] = {"key": None, "data": None}


@app.get("/api/system_info")
def get_system_info():
    cfg_file = ensure_config_exists()
    cfg = config_io.load_config(cfg_file)
    model_cfg = model_adapter.get_public_model_config(cfg)
    stats = engine.get_index_stats()
    upload_dir = get_upload_dir()
    upload_dir.mkdir(parents=True, exist_ok=True)

    # 优先从已建库 SQLite 统计每个知识源的已索引文档数（带 db_mtime/size 缓存，十万级文档毫秒级响应）
    db_file = get_db_file()
    has_db_files = stats["total_files"] > 0 and db_file.exists()
    sources = []

    source_entries: List[tuple] = []
    if cfg.has_section("KNOWLEDGE_SOURCES"):
        for k, v in cfg.items("KNOWLEDGE_SOURCES"):
            v = (v or "").strip()
            if v:
                source_entries.append((k, v))

    db_sig = None
    if has_db_files:
        try:
            st_db = db_file.stat()
            db_sig = (str(db_file), st_db.st_mtime_ns, st_db.st_size, tuple(v for _, v in source_entries))
        except OSError:
            db_sig = None

    cached_counts: Optional[Dict[str, int]] = None
    if db_sig is not None and _SYS_SOURCE_CACHE.get("key") == db_sig:
        cached_counts = _SYS_SOURCE_CACHE.get("counts")

    if cached_counts is None and has_db_files and source_entries:
        cached_counts = {}
        try:
            conn_stat = sqlite3.connect(str(db_file), timeout=2.0)
            try:
                for _, v in source_entries:
                    if not os.path.exists(v):
                        cached_counts[v] = 0
                        continue
                    abs_v = os.path.abspath(v)
                    pref = abs_v if abs_v.endswith(os.sep) else abs_v + os.sep
                    if os.name == "nt":
                        row = conn_stat.execute(
                            "SELECT COUNT(*) FROM files WHERE lower(file_path) = lower(?) OR lower(file_path) LIKE lower(?)",
                            (abs_v, pref + "%"),
                        ).fetchone()
                    else:
                        row = conn_stat.execute(
                            "SELECT COUNT(*) FROM files WHERE file_path = ? OR file_path LIKE ?",
                            (abs_v, pref + "%"),
                        ).fetchone()
                    cached_counts[v] = int(row[0]) if row else 0
            finally:
                conn_stat.close()
            if db_sig is not None:
                _SYS_SOURCE_CACHE["key"] = db_sig
                _SYS_SOURCE_CACHE["counts"] = cached_counts
        except Exception:
            cached_counts = {}

    for k, v in source_entries:
        exists = os.path.exists(v)
        doc_cnt = 0
        if exists:
            if has_db_files and cached_counts is not None:
                doc_cnt = int(cached_counts.get(v, 0))
            elif not has_db_files:
                # 首次尚未建库时仅做轻量有限探测（不跟随符号链接，上限 200 目录防止卡死）
                try:
                    walked_dirs = 0
                    for root, dirs, files in os.walk(v, followlinks=False):
                        walked_dirs += 1
                        if walked_dirs > 200:
                            break
                        dirs[:] = [
                            d
                            for d in dirs
                            if d.lower() not in indexer.IGNORE_DIRS_LOWER
                            and not d.startswith(".")
                            and not os.path.islink(os.path.join(root, d))
                        ]
                        for fl in files:
                            if os.path.splitext(fl)[1].lower() in security_utils.ALLOWED_EXTENSIONS:
                                doc_cnt += 1
                except OSError:
                    pass
        sources.append(
            {
                "id": k,
                "path": v,
                "name": os.path.basename(v.rstrip("/\\")) or v,
                "exists": exists,
                "doc_count": doc_cnt,
            }
        )

    port = cfg.getint("SYSTEM", "port", fallback=8000)
    exclude_rules = config_io.get_exclude_rules(cfg_file)
    try:
        active_prof = notes_store.get_active_model_profile(
            include_secret=False, strict_offline=model_cfg["strict_offline"]
        )
        if active_prof:
            model_cfg["active_profile_id"] = active_prof["id"]
            model_cfg["enabled_models"] = active_prof.get("enabled_models", [])
            model_cfg["last_check_status"] = active_prof.get("last_check_status", "")
            model_cfg["last_check_ms"] = active_prof.get("last_check_ms", 0.0)
            model_cfg["last_check_at"] = active_prof.get("last_check_at", 0.0)
    except Exception:
        pass
    ver_info = updater.get_version_info()
    return {
        "ai_model": model_cfg,
        "boundary": model_cfg["boundary"],
        "app_version": ver_info["app_version"],
        "git_commit": ver_info["commit"],
        "git_branch": ver_info["branch"],
        "git_available": ver_info["git_available"],
        "vector_engine": {
            "model_name": "BAAI/bge-small-zh-v1.5",
            "dimension": 512,
            "vector_ready": stats["vector_ready"],
            "embed_model_cached": stats["embed_model_cached"],
            "type": "本地 SQLite FTS5 全文检索 + 可选 ONNX 语义向量混合引擎",
        },
        "knowledge_sources": sources,
        "exclude_rules": exclude_rules,
        "last_scan_report": _last_scan_report,
        "upload_dir": str(upload_dir),
        "data_dir": str(get_data_dir()),
        "port": port,
        "has_index": stats["has_index"],
        "is_indexing": _is_indexing,
        "total_files": stats["total_files"],
        "total_chunks": stats["total_chunks"],
        "matrix_shape": stats["matrix_shape"],
        "warnings": stats["warnings"],
    }


@app.get("/api/config/model")
def get_model_config_api():
    cfg = config_io.load_config(ensure_config_exists())
    return model_adapter.get_public_model_config(cfg)


@app.post("/api/config/model")
async def save_model_config_api(req: Request):
    try:
        payload = await req.json()
        updated = model_adapter.save_model_settings(payload, get_config_file())
        # 同步更新当前活跃模型档位，保持多档位池与 config.ini 一致
        try:
            active = notes_store.get_active_model_profile(include_secret=False, strict_offline=updated["strict_offline"])
            notes_store.upsert_model_profile(
                {
                    "id": active["id"] if active else "",
                    "name": payload.get("profile_name") or (active["name"] if active else ""),
                    "mode": updated["mode"],
                    "provider": updated["provider"],
                    "api_base": updated["api_base"],
                    "api_key": payload.get("api_key", "__KEEP__"),
                    "model_name": updated["model_name"],
                    "context_profile": updated.get("context_profile", "auto"),
                    "reasoning_effort": updated.get("reasoning_effort", "auto"),
                    "is_active": True,
                },
                strict_offline=updated["strict_offline"],
            )
        except Exception:
            pass
        return {"status": "ok", "message": "模型与隐私配置已保存", "config": updated}
    except (model_adapter.ModelConfigError, ValueError) as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"status": "error", "message": f"保存配置失败：{e}"}, status_code=500)


@app.get("/api/model_profiles")
def list_model_profiles_api():
    cfg = config_io.load_config(ensure_config_exists())
    settings = model_adapter.load_model_settings(cfg)
    profiles = notes_store.list_model_profiles(include_secret=False, strict_offline=settings["strict_offline"])
    active = next((p for p in profiles if p["is_active"]), profiles[0] if profiles else None)
    return {
        "profiles": profiles,
        "active_profile": active,
        "strict_offline": settings["strict_offline"],
        "presets": model_adapter.MODEL_PRESETS,
        "context_profiles": list(model_adapter.CONTEXT_PROFILES.values()),
        "reasoning_efforts": list(model_adapter.REASONING_EFFORTS.values()),
    }


@app.post("/api/model_profiles")
async def upsert_model_profile_api(req: Request):
    try:
        payload = await req.json()
        cfg = config_io.load_config(ensure_config_exists())
        cur = model_adapter.load_model_settings(cfg)
        strict_offline = bool(payload["strict_offline"]) if "strict_offline" in payload else cur["strict_offline"]
        prof = notes_store.upsert_model_profile(payload, strict_offline=strict_offline)
        if payload.get("activate") or prof.get("is_active"):
            prof = notes_store.activate_model_profile(prof["id"], cfg_path=get_config_file()) or prof
            if "strict_offline" in payload or "prompt_preset" in payload or "custom_system_prompt" in payload:
                model_adapter.save_model_settings(
                    {
                        "strict_offline": strict_offline,
                        "prompt_preset": payload.get("prompt_preset", cur["prompt_preset"]),
                        "custom_system_prompt": payload.get("custom_system_prompt", cur["custom_system_prompt"]),
                    },
                    get_config_file(),
                )
        updated_cfg = model_adapter.get_public_model_config(config_io.load_config(get_config_file()))
        return {"status": "ok", "message": f"模型档位「{prof['name']}」已保存", "profile": prof, "config": updated_cfg}
    except (model_adapter.ModelConfigError, ValueError) as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"status": "error", "message": f"保存模型档位失败：{e}"}, status_code=500)


@app.post("/api/model_profiles/{profile_id}/activate")
def activate_model_profile_api(profile_id: str):
    prof = notes_store.activate_model_profile(profile_id, cfg_path=get_config_file())
    if prof is None:
        return JSONResponse({"status": "error", "message": "未找到该模型档位"}, status_code=404)
    updated_cfg = model_adapter.get_public_model_config(config_io.load_config(get_config_file()))
    return {
        "status": "ok",
        "message": f"已切换至模型档位：{prof['name']}",
        "profile": prof,
        "config": updated_cfg,
        "boundary": updated_cfg["boundary"],
    }


@app.delete("/api/model_profiles/{profile_id}")
def delete_model_profile_api(profile_id: str):
    if not notes_store.delete_model_profile(profile_id):
        return JSONResponse({"status": "error", "message": "未找到该模型档位"}, status_code=404)
    active = notes_store.get_active_model_profile(include_secret=False)
    if active:
        notes_store.activate_model_profile(active["id"], cfg_path=get_config_file())
    return {"status": "ok", "message": "已删除模型档位"}


@app.post("/api/model_profiles/quick_switch")
async def quick_switch_model_api(req: Request):
    """主界面顶栏极速切换当前模型名与思考强度（无需重新打开设置弹窗）。"""
    try:
        payload = await req.json()
    except Exception:
        payload = {}

    profile_id = str(payload.get("profile_id") or "").strip() or None
    model_name = payload.get("model_name")
    reasoning_effort = payload.get("reasoning_effort")
    if model_name is not None:
        model_name = str(model_name).strip()
        if not model_name:
            return JSONResponse({"status": "error", "message": "模型名称不能为空"}, status_code=400)

    prof = notes_store.quick_switch_model(
        profile_id=profile_id,
        model_name=model_name,
        reasoning_effort=reasoning_effort,
        cfg_path=get_config_file(),
    )
    if prof is None:
        return JSONResponse({"status": "error", "message": "未找到目标模型通道"}, status_code=404)

    updated_cfg = model_adapter.get_public_model_config(config_io.load_config(get_config_file()))
    effort_label = model_adapter.REASONING_EFFORTS.get(prof["reasoning_effort"], {}).get("short_label", "自动")
    return {
        "status": "ok",
        "message": f"已切换至 {prof['model_name']}（思考强度：{effort_label}）",
        "profile": prof,
        "config": updated_cfg,
        "boundary": updated_cfg["boundary"],
    }


@app.post("/api/models/test")
async def test_model_connection_api(req: Request):
    try:
        payload = await req.json()
    except Exception:
        payload = {}

    stored = model_adapter.load_model_settings(config_io.load_config(ensure_config_exists()))
    merged = dict(stored)
    profile_id = str(payload.get("profile_id") or payload.get("id") or "").strip()
    prof = notes_store.get_model_profile(profile_id, include_secret=True) if profile_id else None
    if prof:
        for k in ("mode", "provider", "api_base", "model_name", "context_profile", "reasoning_effort", "api_key"):
            if prof.get(k) is not None:
                merged[k] = prof[k]
    for k in ("mode", "provider", "api_base", "model_name", "timeout_sec", "context_profile", "reasoning_effort"):
        if k in payload and payload[k] is not None and str(payload[k]).strip() != "":
            merged[k] = payload[k]
    if "strict_offline" in payload:
        merged["strict_offline"] = bool(payload["strict_offline"])
    if "api_key" in payload and payload["api_key"] not in (None, "__KEEP__", ""):
        merged["api_key"] = str(payload["api_key"]).strip()
    elif "api_key" in payload and payload["api_key"] == "" and not prof:
        merged["api_key"] = ""

    res = model_adapter.test_connection(merged)
    if profile_id and prof and payload.get("persist_status", False):
        notes_store.update_profile_check_status(
            profile_id,
            "connected" if res.get("ok") else "failed",
            float(res.get("latency_ms") or 0.0),
        )
    return res


@app.post("/api/models/verify_and_fetch")
async def verify_and_fetch_models_api(req: Request):
    """组合验证接口：一键同时拉取模型列表 + 对当前/首个模型做真实对话握手测试，返回绿/黄/红三态。"""
    try:
        payload = await req.json()
    except Exception:
        payload = {}

    stored = model_adapter.load_model_settings(config_io.load_config(ensure_config_exists()))
    merged = dict(stored)
    profile_id = str(payload.get("profile_id") or payload.get("id") or "").strip()
    prof = notes_store.get_model_profile(profile_id, include_secret=True) if profile_id else None
    if prof:
        for k in ("mode", "provider", "api_base", "model_name", "context_profile", "reasoning_effort", "api_key"):
            if prof.get(k) is not None:
                merged[k] = prof[k]
    for k in ("mode", "provider", "api_base", "timeout_sec", "context_profile", "reasoning_effort"):
        if k in payload and payload[k] is not None and str(payload[k]).strip() != "":
            merged[k] = payload[k]
    if "model_name" in payload and payload["model_name"] is not None:
        merged["model_name"] = str(payload["model_name"]).strip()
    if "strict_offline" in payload:
        merged["strict_offline"] = bool(payload["strict_offline"])

    raw_key = payload.get("api_key", "__KEEP__")
    if raw_key not in (None, "__KEEP__", ""):
        merged["api_key"] = str(raw_key).strip()
    elif prof and prof.get("api_key"):
        merged["api_key"] = str(prof["api_key"]).strip()
    elif raw_key == "__KEEP__":
        merged["api_key"] = str(stored.get("api_key") or "").strip()
    else:
        merged["api_key"] = ""

    try:
        res = model_adapter.verify_and_fetch_models(merged)
    except model_adapter.StrictOfflineBlockedError as e:
        return JSONResponse(
            {
                "ok": False,
                "status": "failed",
                "models": [],
                "count": 0,
                "latency_ms": 0.0,
                "checked_model": merged.get("model_name", ""),
                "message": str(e),
            },
            status_code=403,
        )
    except (model_adapter.ModelConfigError, ValueError) as e:
        return JSONResponse(
            {
                "ok": False,
                "status": "failed",
                "models": [],
                "count": 0,
                "latency_ms": 0.0,
                "checked_model": merged.get("model_name", ""),
                "message": str(e),
            },
            status_code=400,
        )

    if profile_id and prof and payload.get("persist_status", True):
        if (merged.get("api_base") or "").strip() == (prof.get("api_base") or "").strip():
            notes_store.update_profile_check_status(
                profile_id,
                res.get("status", ""),
                float(res.get("latency_ms") or 0.0),
            )
    return res


@app.post("/api/models/fetch_list")
async def fetch_model_list_api(req: Request):
    try:
        payload = await req.json()
    except Exception:
        payload = {}

    stored = model_adapter.load_model_settings(config_io.load_config(ensure_config_exists()))
    profile_id = str(payload.get("profile_id") or payload.get("id") or "").strip()
    prof = notes_store.get_model_profile(profile_id, include_secret=True) if profile_id else None

    api_base = str(payload.get("api_base") or (prof["api_base"] if prof else "") or stored["api_base"]).strip()
    mode = str(payload.get("mode") or (prof["mode"] if prof else "") or stored["mode"] or "cloud_global").strip().lower()
    strict_offline = (
        bool(payload["strict_offline"])
        if "strict_offline" in payload
        else bool(stored.get("strict_offline", False))
    )
    timeout_sec = max(1.0, min(float(payload.get("timeout_sec") or 10.0), 30.0))

    raw_key = payload.get("api_key", "__KEEP__")
    if raw_key not in (None, "__KEEP__", ""):
        resolved_key = str(raw_key).strip()
    elif prof and prof.get("api_key"):
        resolved_key = str(prof["api_key"]).strip()
    elif raw_key == "__KEEP__":
        resolved_key = str(stored.get("api_key") or "").strip()
    else:
        resolved_key = ""

    try:
        return model_adapter.fetch_endpoint_models(
            api_base=api_base,
            api_key=resolved_key,
            mode=mode,
            strict_offline=strict_offline,
            timeout_sec=timeout_sec,
        )
    except model_adapter.StrictOfflineBlockedError as e:
        return JSONResponse(
            {"ok": False, "models": [], "count": 0, "latency_ms": 0.0, "message": str(e)},
            status_code=403,
        )
    except (model_adapter.ModelConfigError, ValueError) as e:
        return JSONResponse(
            {"ok": False, "models": [], "count": 0, "latency_ms": 0.0, "message": str(e)},
            status_code=400,
        )


@app.get("/api/models/local_discover")
def discover_local_models_get_api():
    stored = model_adapter.load_model_settings(config_io.load_config(ensure_config_exists()))
    strict_offline = bool(stored.get("strict_offline", False))
    try:
        return model_adapter.discover_local_services(endpoints=None, strict_offline=strict_offline)
    except (model_adapter.StrictOfflineBlockedError, model_adapter.ModelConfigError) as e:
        return JSONResponse({"ok": False, "models": [], "services": [], "message": str(e)}, status_code=403)


@app.post("/api/models/local_discover")
async def discover_local_models_api(req: Request):
    try:
        payload = await req.json()
    except Exception:
        payload = {}
    stored = model_adapter.load_model_settings(config_io.load_config(ensure_config_exists()))
    strict_offline = bool(payload.get("strict_offline", stored.get("strict_offline", False)))
    endpoints = payload.get("endpoints")
    single_base = str(payload.get("api_base") or "").strip()
    timeout_sec = float(payload.get("timeout_sec") or 1.2)
    timeout_sec = max(0.3, min(timeout_sec, 5.0))

    try:
        if isinstance(endpoints, list) and endpoints:
            return model_adapter.discover_local_services(
                endpoints=endpoints,
                strict_offline=strict_offline,
                timeout_sec=timeout_sec,
            )
        if single_base and not payload.get("scan_all"):
            return model_adapter.discover_local_services(
                endpoints=[single_base],
                strict_offline=strict_offline,
                timeout_sec=timeout_sec,
            )
        return model_adapter.discover_local_services(
            endpoints=None,
            strict_offline=strict_offline,
            timeout_sec=timeout_sec,
        )
    except (model_adapter.StrictOfflineBlockedError, model_adapter.ModelConfigError) as e:
        return JSONResponse({"ok": False, "models": [], "services": [], "message": str(e)}, status_code=403)


@app.get("/api/mcp/config")
def get_mcp_config_api():
    """生成可直接复制到外部 AI 宿主的脱敏标准本地 MCP 配置 JSON（绝不包含任何 API Key）。"""
    import mcp_server

    venv_py = APP_DIR / ".venv" / ("Scripts/python.exe" if sys.platform.startswith("win") else "bin/python")
    python_cmd = str(venv_py) if venv_py.exists() else sys.executable
    mcp_script = str((APP_DIR / "mcp_server.py").resolve())
    data_dir = str(get_data_dir())

    client_config = {
        "mcpServers": {
            "starsky-knowledge-brain": {
                "command": python_cmd,
                "args": [mcp_script],
                "env": {
                    "STARSKY_DATA_DIR": data_dir,
                },
            }
        }
    }
    return {
        "server_name": mcp_server.SERVER_NAME,
        "protocol_version": mcp_server.PROTOCOL_VERSION,
        "transport": "stdio",
        "command": python_cmd,
        "script_path": mcp_script,
        "data_dir": data_dir,
        "tools": [
            {"name": t["name"], "description": t["description"]}
            for t in mcp_server.MCP_TOOLS
        ],
        "client_config": client_config,
        "client_config_json": json.dumps(client_config, ensure_ascii=False, indent=2),
    }


@app.post("/api/search")
async def search_local_api(req: Request):
    body = await req.json()
    query = str(body.get("query") or "").strip()
    top_k = int(body.get("top_k") or 12)
    scope_paths = body.get("scope_paths") or []
    use_vector = str(body.get("use_vector") or "auto")
    record_history = bool(body.get("record_history", True))
    if not isinstance(scope_paths, list):
        scope_paths = []
    out = engine.search_local(query=query, top_k=top_k, scope_paths=scope_paths, use_vector=use_vector)
    if record_history and query:
        scope_summary = f"限定 {len(scope_paths)} 项" if scope_paths else "全部文档"
        try:
            notes_store.record_search_history(
                query=query,
                mode="search",
                scope_summary=scope_summary,
                hit_count=len(out.get("results") or []),
                search_ms=float(out.get("search_ms") or 0.0),
            )
        except Exception:
            pass
    return out


@app.post("/api/ask_stream")
async def ask_stream_api(req: Request):
    body = await req.json()
    q = str(body.get("query") or "").strip()
    scope_paths = body.get("scope_paths") or []
    selected_chunks = body.get("selected_chunks") or None
    top_k = body.get("top_k")
    pipeline_mode = str(body.get("pipeline_mode") or "single")
    local_profile_id = body.get("local_profile_id")
    cloud_profile_id = body.get("cloud_profile_id")
    if not isinstance(scope_paths, list):
        scope_paths = []

    if q:
        if selected_chunks:
            scope_summary = f"精选 {len(selected_chunks)} 条片段"
        elif scope_paths:
            scope_summary = f"限定 {len(scope_paths)} 项"
        else:
            scope_summary = "全部文档"
        try:
            notes_store.record_search_history(
                query=q,
                mode="ai",
                scope_summary=scope_summary,
                hit_count=len(selected_chunks) if selected_chunks else 0,
                search_ms=0.0,
            )
        except Exception:
            pass

    return StreamingResponse(
        engine.ask_stream(
            q,
            top_k=top_k,
            scope_paths=scope_paths,
            selected_chunks=selected_chunks,
            pipeline_mode=pipeline_mode,
            local_profile_id=local_profile_id,
            cloud_profile_id=cloud_profile_id,
        ),
        media_type="application/x-ndjson",
    )


@app.post("/api/upload")
async def upload_files_api(files: List[UploadFile] = File(...)):
    cfg = config_io.load_config(ensure_config_exists())
    max_mb = cfg.getint("SYSTEM", "max_upload_mb", fallback=50)
    max_bytes = max_mb * 1024 * 1024

    upload_dir = get_upload_dir()
    upload_dir.mkdir(parents=True, exist_ok=True)

    saved: List[Dict[str, Any]] = []
    rejected: List[Dict[str, str]] = []

    for file in files:
        raw_name = file.filename or ""
        ok, safe_name, err = security_utils.sanitize_filename(raw_name)
        if not ok:
            rejected.append({"file": raw_name or "(未命名)", "reason": err})
            continue

        content = await file.read()
        if len(content) == 0:
            rejected.append({"file": raw_name, "reason": "文件内容为空"})
            continue
        if len(content) > max_bytes:
            rejected.append({"file": raw_name, "reason": f"超过单文件大小上限（{max_mb} MB）"})
            continue

        dest = security_utils.resolve_unique_upload_path(upload_dir, safe_name)
        dest.write_bytes(content)
        saved.append({"original": raw_name, "saved_as": dest.name, "path": str(dest), "size": len(content)})

    if saved:
        config_io.upsert_source(get_config_file(), str(upload_dir))

    status_code = 200 if saved or not rejected else 400
    msg = f"已上传 {len(saved)} 份文档"
    if rejected:
        msg += f"，{len(rejected)} 份未通过安全校验"
    if saved:
        msg += "；点击「扫描入库」即可纳入本地索引。"

    return JSONResponse(
        {
            "status": "ok" if saved else "error",
            "count": len(saved),
            "files": [s["saved_as"] for s in saved],
            "saved": saved,
            "rejected": rejected,
            "message": msg,
        },
        status_code=status_code,
    )


@app.post("/api/scan")
async def trigger_scan_api(req: Request):
    global _is_indexing
    retry_files: List[str] | None = None
    try:
        raw_body = await req.body()
        if raw_body:
            body = json.loads(raw_body.decode("utf-8"))
            if isinstance(body, dict):
                if isinstance(body.get("retry_files"), list) and body["retry_files"]:
                    retry_files = [str(p) for p in body["retry_files"] if str(p).strip()]
                elif body.get("retry_failed"):
                    rf = _last_scan_report.get("retryable_files") if isinstance(_last_scan_report, dict) else []
                    if rf:
                        retry_files = list(rf)
    except Exception:
        retry_files = None

    with _scan_lock:
        if _is_indexing:
            return {"status": "already_running", "message": "增量扫描任务正在运行中，请稍候"}
        _scan_cancel_event.clear()
        _scan_logs.clear()
        _is_indexing = True
        threading.Thread(target=_bg_scan_worker, args=(retry_files,), daemon=True).start()
        msg = (
            f"已启动 {len(retry_files)} 份失败文档重试扫描"
            if retry_files
            else "已启动本地文档增量扫描与建库"
        )
        return {"status": "started", "retry_mode": bool(retry_files), "message": msg}


@app.post("/api/scan/cancel")
def cancel_scan_api():
    with _scan_lock:
        if not _is_indexing:
            return {"status": "idle", "cancelled": False, "message": "当前没有正在运行的扫描任务"}
        _scan_cancel_event.set()
        _on_scan_progress(
            "cancelling",
            int(_scan_progress.get("percent") or 0),
            "已收到取消指令，正在安全收尾当前文件（绝不损坏已有索引）...",
            _scan_progress.get("data"),
        )
        return {
            "status": "cancelling",
            "cancelled": True,
            "message": "已发送取消信号，正在安全中止扫描...",
        }


@app.get("/api/scan/progress")
def get_scan_progress_api():
    return {
        "is_indexing": _is_indexing,
        "cancel_requested": _scan_cancel_event.is_set(),
        "progress": _scan_progress,
        "scan_report": _last_scan_report,
        "logs": _scan_logs[-40:],
    }


@app.get("/api/sources/candidates")
def get_source_candidates_api(custom_candidates: str | None = None):
    """安全返回常见用户资料区与非系统数据盘候选（绝不递归遍历未勾选目录）。"""
    parsed_custom = None
    if custom_candidates is not None and custom_candidates.strip():
        try:
            loaded = json.loads(custom_candidates)
            if isinstance(loaded, list):
                parsed_custom = loaded
            else:
                raise HTTPException(status_code=400, detail="custom_candidates 必须是 JSON 数组")
        except HTTPException:
            raise
        except Exception:
            parsed_custom = [p.strip() for p in custom_candidates.split(",") if p.strip()]

    res = security_utils.discover_roots(custom_candidates=parsed_custom)
    res["default_ignored_dirs"] = sorted(indexer.IGNORE_DIRS)
    res["default_sensitive_keywords"] = list(indexer.SENSITIVE_NAME_KEYWORDS)
    return res


@app.get("/api/config/excludes")
def get_exclude_rules_api():
    cfg_file = ensure_config_exists()
    rules = config_io.get_exclude_rules(cfg_file)
    return {
        "exclude_dirs": rules["exclude_dirs"],
        "exclude_keywords": rules["exclude_keywords"],
        "builtin_ignore_dirs": sorted(indexer.IGNORE_DIRS),
        "builtin_sensitive_keywords": list(indexer.SENSITIVE_NAME_KEYWORDS),
    }


@app.post("/api/config/excludes")
async def save_exclude_rules_api(req: Request):
    try:
        body = await req.json()
        exclude_dirs = body.get("exclude_dirs", [])
        exclude_keywords = body.get("exclude_keywords", [])
        saved = config_io.save_exclude_rules(get_config_file(), exclude_dirs, exclude_keywords)
        return {
            "status": "ok",
            "message": f"排除规则已保存（排除目录 {len(saved['exclude_dirs'])} 条，排除关键词 {len(saved['exclude_keywords'])} 条）",
            "exclude_dirs": saved["exclude_dirs"],
            "exclude_keywords": saved["exclude_keywords"],
        }
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@app.post("/api/config/sources")
async def update_sources_api(req: Request):
    try:
        body = await req.json()
        raw_paths = body.get("paths")
        if isinstance(raw_paths, list):
            added: List[str] = []
            existed: List[str] = []
            rejected: List[Dict[str, str]] = []
            for p_item in raw_paths:
                p_str = str(p_item or "").strip()
                if not p_str:
                    continue
                expanded = os.path.abspath(os.path.expanduser(p_str))
                if not os.path.exists(expanded) or not os.path.isdir(expanded):
                    rejected.append({"path": p_str, "reason": "目录不存在或不是文件夹"})
                    continue
                result = config_io.upsert_source(get_config_file(), expanded)
                if result == "added":
                    added.append(expanded)
                else:
                    existed.append(expanded)
            if not added and not existed and rejected:
                return JSONResponse(
                    {"status": "error", "message": "所选路径均不存在或不是有效文件夹", "rejected": rejected},
                    status_code=400,
                )
            msg = f"批量关联完成：新增 {len(added)} 个目录，已存在 {len(existed)} 个"
            if rejected:
                msg += f"，跳过无效路径 {len(rejected)} 个"
            return {
                "status": "ok",
                "added": added,
                "existed": existed,
                "rejected": rejected,
                "message": msg,
            }

        new_path = str(body.get("path") or "").strip()
        if not new_path:
            return JSONResponse({"status": "error", "message": "路径不能为空"}, status_code=400)
        expanded = os.path.abspath(os.path.expanduser(new_path))
        if not os.path.exists(expanded) or not os.path.isdir(expanded):
            return JSONResponse({"status": "error", "message": f"目录不存在或不是文件夹：{new_path}"}, status_code=400)

        result = config_io.upsert_source(get_config_file(), expanded)
        if result == "exists":
            return {"status": "ok", "path": expanded, "message": "该目录已在知识库列表中"}
        return {"status": "ok", "path": expanded, "message": f"已关联知识目录：{expanded}"}
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@app.post("/api/delete_source")
async def delete_source_api(req: Request):
    try:
        body = await req.json()
        target_path = str(body.get("path") or "").strip()
        if not target_path:
            return JSONResponse({"status": "error", "message": "路径不能为空"}, status_code=400)
        config_io.remove_source(get_config_file(), target_path)
        return {"status": "ok", "message": f"已移除知识目录：{target_path}"}
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@app.post("/api/pick_folder")
def pick_folder_api():
    ok, chosen, msg = security_utils.pick_folder_native()
    if not ok or not chosen:
        return {"status": "cancelled", "path": "", "message": msg}
    result = config_io.upsert_source(get_config_file(), chosen)
    return {
        "status": "ok",
        "path": chosen,
        "added": result == "added",
        "message": f"已关联知识目录：{chosen}" if result == "added" else "该目录已在知识库列表中",
    }


@app.post("/api/open_location")
async def open_location_api(req: Request):
    body = await req.json()
    target = str(body.get("path") or "").strip()
    ok, resolved, err = security_utils.is_path_allowed(target, must_exist=True)
    if not ok or resolved is None:
        return JSONResponse({"status": "error", "message": err}, status_code=403)
    opened, msg = security_utils.open_file_location(resolved)
    if not opened:
        return JSONResponse({"status": "error", "message": msg}, status_code=500)
    return {"status": "ok", "path": str(resolved), "message": msg}


@app.post("/api/open_file")
async def open_file_api(req: Request):
    body = await req.json()
    target = str(body.get("path") or "").strip()
    ok, resolved, err = security_utils.is_path_allowed(target, must_exist=True)
    if not ok or resolved is None:
        return JSONResponse({"status": "error", "message": err}, status_code=403)
    opened, msg = security_utils.open_file_native(resolved)
    if not opened:
        return JSONResponse({"status": "error", "message": msg}, status_code=400)
    return {"status": "ok", "path": str(resolved), "message": msg}


@app.get("/api/catalog")
def get_catalog_api(max_files: int = 1500):
    db_file = get_db_file()
    docs_file = get_docs_file()
    max_files = max(100, min(int(max_files or 1500), 10000))

    if db_file.exists():
        try:
            st_db = db_file.stat()
            cache_key = (str(db_file), st_db.st_mtime_ns, st_db.st_size, max_files)
            if _CATALOG_CACHE.get("key") == cache_key and _CATALOG_CACHE.get("data") is not None:
                return _CATALOG_CACHE["data"]
        except OSError:
            cache_key = None

        files_map: Dict[str, Dict[str, Any]] = {}
        ext_stats: Dict[str, int] = {}
        total_files = 0
        total_chunks = 0
        try:
            conn = sqlite3.connect(str(db_file), timeout=3.0)
            conn.row_factory = sqlite3.Row
            try:
                agg_rows = conn.execute(
                    "SELECT lower(COALESCE(NULLIF(ext,''), 'txt')) AS ext_name, COUNT(*) AS cnt, COALESCE(SUM(chunk_count), 0) AS chunks FROM files GROUP BY ext_name"
                ).fetchall()
                for ar in agg_rows:
                    cnt = int(ar["cnt"])
                    ext_stats[str(ar["ext_name"])] = cnt
                    total_files += cnt
                    total_chunks += int(ar["chunks"])

                rows = conn.execute(
                    "SELECT file_path, file_name, category, ext, chunk_count, status, warning "
                    "FROM files ORDER BY chunk_count DESC, file_name ASC LIMIT ?",
                    (max_files,),
                ).fetchall()
                for r in rows:
                    ext = (r["ext"] or "txt").lower()
                    src = r["file_path"]
                    folder = os.path.basename(os.path.dirname(src)) or r["category"]
                    files_map[src] = {
                        "name": r["file_name"],
                        "category": r["category"],
                        "folder": folder,
                        "folder_path": os.path.dirname(src),
                        "ext": ext,
                        "source": src,
                        "chunks": int(r["chunk_count"]),
                        "status": r["status"],
                        "warning": r["warning"],
                    }
            finally:
                conn.close()
        except Exception:
            files_map = {}

        if total_files > 0 or files_map:
            folders_dict: Dict[str, Dict[str, Any]] = {}
            for item in files_map.values():
                fp_key = item["folder_path"] or item["folder"]
                if fp_key not in folders_dict:
                    folders_dict[fp_key] = {
                        "folder_name": item["folder"],
                        "folder_path": item["folder_path"],
                        "files_count": 0,
                        "chunks_count": 0,
                        "files": [],
                    }
                folders_dict[fp_key]["files_count"] += 1
                folders_dict[fp_key]["chunks_count"] += item["chunks"]
                folders_dict[fp_key]["files"].append(
                    {
                        "name": item["name"],
                        "ext": item["ext"],
                        "chunks": item["chunks"],
                        "source": item["source"],
                        "status": item["status"],
                        "warning": item["warning"],
                    }
                )
            folder_list = sorted(folders_dict.values(), key=lambda x: (-x["chunks_count"], x["folder_name"]))
            for fl in folder_list:
                fl["files"].sort(key=lambda x: x["name"])
            result = {
                "total_files": total_files,
                "total_chunks": total_chunks,
                "displayed_files": len(files_map),
                "truncated": total_files > len(files_map),
                "ext_stats": ext_stats,
                "folders": folder_list,
            }
            if cache_key is not None:
                _CATALOG_CACHE["key"] = cache_key
                _CATALOG_CACHE["data"] = result
            return result

    files_map = {}
    ext_stats = {}
    total_chunks = 0
    if docs_file.exists():
        try:
            if docs_file.stat().st_size > 30 * 1024 * 1024:
                return {"total_files": 0, "total_chunks": 0, "ext_stats": {}, "folders": [], "truncated": True}
            docs = json.loads(docs_file.read_text(encoding="utf-8"))
            total_chunks = len(docs)
            for d in docs:
                src = d.get("source", "")
                fn = d.get("file_name", "")
                cat = d.get("category", "知识库")
                if not fn:
                    continue
                ext = os.path.splitext(fn)[1].lower().lstrip(".") or "txt"
                key = src or f"{cat}_{fn}"
                if key not in files_map:
                    ext_stats[ext] = ext_stats.get(ext, 0) + 1
                    files_map[key] = {
                        "name": fn,
                        "category": cat,
                        "folder": os.path.basename(os.path.dirname(src)) or cat,
                        "folder_path": os.path.dirname(src),
                        "ext": ext,
                        "source": src,
                        "chunks": 0,
                        "status": "indexed",
                        "warning": "",
                    }
                files_map[key]["chunks"] += 1
        except Exception as e:
            return {"error": str(e), "total_files": 0, "total_chunks": 0, "categories": [], "ext_stats": {}}

    folders_dict = {}
    for item in files_map.values():
        fp_key = item["folder_path"] or item["folder"]
        if fp_key not in folders_dict:
            folders_dict[fp_key] = {
                "folder_name": item["folder"],
                "folder_path": item["folder_path"],
                "files_count": 0,
                "chunks_count": 0,
                "files": [],
            }
        folders_dict[fp_key]["files_count"] += 1
        folders_dict[fp_key]["chunks_count"] += item["chunks"]
        folders_dict[fp_key]["files"].append(
            {
                "name": item["name"],
                "ext": item["ext"],
                "chunks": item["chunks"],
                "source": item["source"],
                "status": item["status"],
                "warning": item["warning"],
            }
        )

    folder_list = sorted(folders_dict.values(), key=lambda x: (-x["chunks_count"], x["folder_name"]))
    for fl in folder_list:
        fl["files"].sort(key=lambda x: x["name"])

    return {
        "total_files": len(files_map),
        "total_chunks": total_chunks,
        "ext_stats": ext_stats,
        "folders": folder_list,
    }


# --- 便签贴 CRUD (本地 SQLite 持久化与分类归档) ---


@app.get("/api/notes")
def list_notes_api(category: str = "", tag: str = "", q: str = "", pinned: str = ""):
    pinned_bool = None
    if pinned.lower() in {"1", "true", "yes"}:
        pinned_bool = True
    elif pinned.lower() in {"0", "false", "no"}:
        pinned_bool = False
    notes = notes_store.list_notes(category=category, tag=tag, q=q, pinned=pinned_bool)
    meta = notes_store.get_note_categories()
    return {"notes": notes, "categories": meta["categories"], "tags": meta["tags"], "total": meta["total"]}


@app.get("/api/notes/categories")
def list_note_categories_api():
    return notes_store.get_note_categories()


@app.post("/api/notes")
async def create_note_api(req: Request):
    body = await req.json()
    try:
        note = notes_store.create_note(body)
        return {"status": "ok", "note": note}
    except ValueError as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=400)


@app.put("/api/notes/{note_id}")
async def update_note_api(note_id: str, req: Request):
    body = await req.json()
    updated = notes_store.update_note(note_id, body)
    if updated is None:
        return JSONResponse({"status": "error", "message": "未找到该便签"}, status_code=404)
    return {"status": "ok", "note": updated}


@app.delete("/api/notes/{note_id}")
def delete_note_api(note_id: str):
    if not notes_store.delete_note(note_id):
        return JSONResponse({"status": "error", "message": "未找到该便签"}, status_code=404)
    return {"status": "ok"}


# --- 查找历史本地持久化与收藏归类 ---


@app.get("/api/search/history")
def list_search_history_api(starred: str = "", category: str = "", q: str = "", limit: int = 80):
    starred_bool = None
    if starred.lower() in {"1", "true", "yes"}:
        starred_bool = True
    elif starred.lower() in {"0", "false", "no"}:
        starred_bool = False
    return notes_store.list_search_history(starred=starred_bool, category=category, q=q, limit=limit)


@app.post("/api/search/history/{hist_id}/star")
async def star_search_history_api(hist_id: str, req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    starred = body.get("starred") if "starred" in body else None
    category = body.get("category") if "category" in body else None
    updated = notes_store.star_search_history(hist_id, starred=starred, category=category)
    if updated is None:
        return JSONResponse({"status": "error", "message": "未找到该检索历史"}, status_code=404)
    return {"status": "ok", "item": updated}


@app.delete("/api/search/history/{hist_id}")
def delete_search_history_item_api(hist_id: str):
    if not notes_store.delete_search_history_item(hist_id):
        return JSONResponse({"status": "error", "message": "未找到该检索历史"}, status_code=404)
    return {"status": "ok"}


@app.delete("/api/search/history")
def clear_search_history_api(keep_starred: bool = False):
    deleted = notes_store.clear_search_history(keep_starred=keep_starred)
    return {"status": "ok", "deleted": deleted}


# --- 对话历史 ---

@app.get("/api/history")
def get_history_api():
    hf = get_history_file()
    if hf.exists():
        try:
            return json.loads(hf.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


@app.post("/api/history")
async def save_history_api(req: Request):
    try:
        data = await req.json()
        _atomic_write_json(get_history_file(), data)
        return {"status": "ok"}
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@app.delete("/api/history")
def clear_history_api():
    try:
        hf = get_history_file()
        if hf.exists():
            hf.unlink()
        return {"status": "ok"}
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


# --- 多格式导出接口 ---

@app.post("/api/export/markdown")
async def export_markdown_api(req: Request):
    payload = await req.json()
    filename, data = exporter.export_markdown(payload)
    return Response(
        content=data,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": _content_disposition(filename)},
    )


@app.post("/api/export/html")
async def export_html_api(req: Request):
    payload = await req.json()
    filename, data = exporter.export_html(payload)
    inline = bool(payload.get("inline", False))
    headers = {} if inline else {"Content-Disposition": _content_disposition(filename)}
    return Response(content=data, media_type="text/html; charset=utf-8", headers=headers)


@app.post("/api/export/table")
async def export_table_api(req: Request):
    payload = await req.json()
    fmt = str(payload.get("format") or "xlsx").strip().lower()
    if fmt == "csv":
        filename, data = exporter.export_csv(payload)
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": _content_disposition(filename)},
        )
    if fmt == "xlsx":
        filename, data = exporter.export_xlsx(payload)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": _content_disposition(filename)},
        )
    return JSONResponse({"status": "error", "message": f"不支持的表格格式：{fmt}"}, status_code=400)


# --- 内置 GitHub 安全检查更新与平滑自重启 ---


@app.get("/api/update/info")
def get_update_info_api():
    """纯本地读取当前版本与仓库元数据（绝不联网）。"""
    cfg = config_io.load_config(ensure_config_exists())
    settings = model_adapter.load_model_settings(cfg)
    info = updater.get_version_info()
    info["strict_offline"] = bool(settings.get("strict_offline", False))
    return info


@app.post("/api/update/check")
def check_update_api():
    """仅用户主动点击时触发：检查 GitHub 远端分支是否有新更新。"""
    cfg = config_io.load_config(ensure_config_exists())
    settings = model_adapter.load_model_settings(cfg)
    strict_offline = bool(settings.get("strict_offline", False))
    res = updater.check_for_updates(strict_offline=strict_offline)
    if res.get("blocked_offline"):
        return JSONResponse(res, status_code=403)
    return res


@app.post("/api/update/apply")
def apply_update_api():
    """安全快进拉取更新、同步依赖、失败自动回退。"""
    cfg = config_io.load_config(ensure_config_exists())
    settings = model_adapter.load_model_settings(cfg)
    strict_offline = bool(settings.get("strict_offline", False))
    res = updater.apply_update(strict_offline=strict_offline, run_sync=True)
    if res.get("blocked_offline"):
        return JSONResponse(res, status_code=403)
    if res.get("dirty"):
        return JSONResponse(res, status_code=409)
    return res


@app.post("/api/update/restart")
def restart_after_update_api(req: Request):
    """平滑自重启：先返回 200 OK，再后台拉起新实例并优雅退出旧进程。"""
    cfg = config_io.load_config(ensure_config_exists())
    port = cfg.getint("SYSTEM", "port", fallback=8000)
    try:
        import launcher_service

        rt = launcher_service.read_runtime_info()
        if rt and rt.get("port"):
            port = int(rt["port"])
        elif req.url.port:
            port = int(req.url.port)
    except Exception:
        if req.url.port:
            port = int(req.url.port)

    return updater.schedule_self_restart(port=port, delay_sec=0.6)


@app.post("/api/shutdown")
def shutdown_api():
    """优雅退出本机服务并清理 runtime.json。"""
    if os.environ.get("STARSKY_DISABLE_SHUTDOWN") == "1":
        return {"status": "ok", "message": "测试模式下已模拟停止服务"}

    def _delayed_stop():
        time.sleep(0.2)
        try:
            import launcher_service

            launcher_service.cleanup_runtime_info(expected_pid=os.getpid())
        except Exception:
            pass
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            os._exit(0)

    threading.Thread(target=_delayed_stop, daemon=True).start()
    return {"status": "ok", "message": "服务正在优雅关闭，您可以安全关闭此页面"}


def main() -> None:
    cfg = config_io.load_config(ensure_config_exists())
    port = cfg.getint("SYSTEM", "port", fallback=8000)
    print(f"启动星空本地知识大脑 Web 服务 -> http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
