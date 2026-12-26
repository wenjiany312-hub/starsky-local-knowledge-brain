"""
星空本地知识大脑 · 升级版 Web 问答与管控服务 (V6 全功能交互版)
"""

import os
import sys
import json
import time
import threading
from typing import List
from fastapi import FastAPI, Request, File, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
import uvicorn
from vector_engine import KnowledgeEngine, load_config
import config_io
import indexer

app = FastAPI(title="星空本地私有知识大脑 V6")
engine = KnowledgeEngine(auto_load=True)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_HTML_PATH = os.path.join(BASE_DIR, "index.html")
HISTORY_FILE = os.path.join(BASE_DIR, "chat_history.json")
CONFIG_FILE = os.path.join(BASE_DIR, "config.ini")
UPLOAD_DIR = os.path.join(BASE_DIR, "knowledge_files")
os.makedirs(UPLOAD_DIR, exist_ok=True)

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="48" fill="#0f172a" stroke="#38bdf8" stroke-width="4"/><path d="M50 20 L30 55 L48 55 L42 80 L70 45 L52 45 Z" fill="#38bdf8"/></svg>"""

# 扫描建库状态与全局日志队列
_is_indexing = False
_scan_lock = threading.Lock()
_scan_progress = {
    "status": "idle",
    "percent": 0,
    "message": "就绪",
    "data": {}
}
_scan_logs = []

def _on_scan_progress(status, percent, msg, data=None):
    global _scan_progress, _scan_logs
    _scan_progress = {
        "status": status,
        "percent": percent,
        "message": msg,
        "data": data or {}
    }
    t_str = time.strftime("%H:%M:%S")
    _scan_logs.append(f"[{t_str}] {msg}")
    if len(_scan_logs) > 100:
        _scan_logs = _scan_logs[-100:]

def _bg_scan_worker():
    global _is_indexing
    try:
        _on_scan_progress("start", 5, "正在启动全盘文档扫描与建库线程...")
        success, msg = indexer.build_index(_on_scan_progress)
        if success:
            _on_scan_progress("done", 100, msg)
            try:
                engine.load()
            except Exception:
                pass
        else:
            _on_scan_progress("error", 0, f"建库失败: {msg}")
    except Exception as e:
        _on_scan_progress("error", 0, f"扫描建库异常: {str(e)}")
    finally:
        _is_indexing = False

@app.get("/favicon.ico")
def get_favicon():
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")

@app.get("/marked.min.js")
def get_marked_js():
    js_path = os.path.join(BASE_DIR, "marked.min.js")
    if os.path.exists(js_path):
        return FileResponse(js_path, media_type="application/javascript")
    fallback = (
        "window.marked=window.marked||{parse:function(t){"
        "return String(t||'').replace(/&/g,'&amp;').replace(/</g,'&lt;')"
        ".replace(/>/g,'&gt;').replace(/\\n/g,'<br>');}};"
    )
    return Response(content=fallback, media_type="application/javascript")

@app.get("/", response_class=HTMLResponse)
def index():
    if os.path.exists(INDEX_HTML_PATH):
        with open(INDEX_HTML_PATH, "r", encoding="utf-8") as f:
            content = f.read()
            return HTMLResponse(content=content, headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0"
            })
    return "<h1>index.html not found</h1>"

@app.get("/api/system_info")
def get_system_info():
    cfg = load_config()
    model_name = cfg.get("AI_MODEL", "model_name", fallback="deepseek-flash")
    api_base = cfg.get("AI_MODEL", "api_base", fallback="https://api.deepseek.com/chat/completions")
    api_key = cfg.get("AI_MODEL", "api_key", fallback="")
    
    masked_key = ""
    if api_key:
        if len(api_key) > 8:
            masked_key = api_key[:6] + "..." + api_key[-4:]
        else:
            masked_key = "已配置"

    sources = []
    if cfg.has_section("KNOWLEDGE_SOURCES"):
        for k, v in cfg.items("KNOWLEDGE_SOURCES"):
            v = v.strip()
            if v:
                # 统计文件夹内文档数
                doc_cnt = 0
                if os.path.exists(v):
                    try:
                        for root, _, files in os.walk(v):
                            for fl in files:
                                if os.path.splitext(fl)[1].lower() in [".pdf", ".docx", ".xlsx", ".xls", ".txt", ".md", ".jsonl", ".yaml"]:
                                    doc_cnt += 1
                    except Exception:
                        pass
                sources.append({
                    "id": k,
                    "path": v,
                    "exists": os.path.exists(v),
                    "doc_count": doc_cnt
                })

    docs_file = os.path.join(BASE_DIR, "brain_data", "documents.json")
    vec_file = os.path.join(BASE_DIR, "brain_data", "vectors.npy")
    has_index = os.path.exists(docs_file) and os.path.exists(vec_file)
    
    total_docs = len(engine.documents) if engine.documents else 0
    matrix_shape = list(engine.vectors.shape) if engine.vectors is not None else [0, 0]

    return {
        "ai_model": {
            "model_name": model_name,
            "api_base": api_base,
            "api_key_masked": masked_key,
            "type": "云端推理大模型 (OpenAI兼容协议)"
        },
        "vector_engine": {
            "model_name": "BAAI/bge-small-zh-v1.5",
            "dimension": 512,
            "type": "本地离线向量引擎 (ONNX CPU极速推理，数据零泄露)"
        },
        "knowledge_sources": sources,
        "upload_dir": UPLOAD_DIR,
        "has_index": has_index,
        "is_indexing": _is_indexing,
        "total_chunks": total_docs,
        "matrix_shape": matrix_shape
    }

@app.post("/api/upload")
async def upload_files_api(files: List[UploadFile] = File(...)):
    saved = []
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    for file in files:
        if not file.filename:
            continue
        safe_name = os.path.basename(file.filename)
        dest = os.path.join(UPLOAD_DIR, safe_name)
        with open(dest, "wb") as f:
            content = await file.read()
            f.write(content)
        saved.append(safe_name)

    if UPLOAD_DIR.lower() not in [p.lower() for p in config_io.list_sources(CONFIG_FILE)]:
        config_io.upsert_source(CONFIG_FILE, UPLOAD_DIR)

    return {
        "status": "ok",
        "count": len(saved),
        "files": saved,
        "message": f"成功添加 {len(saved)} 份文档！点击【立即扫描入库】即可解析加入大脑。"
    }

@app.post("/api/scan")
def trigger_scan_api():
    global _is_indexing
    with _scan_lock:
        if _is_indexing:
            return {"status": "already_running", "message": "扫描建库任务正在执行中，请勿重复触发"}
        _is_indexing = True
        threading.Thread(target=_bg_scan_worker, daemon=True).start()
        return {"status": "started", "message": "本地文档扫描建库任务已成功启动！"}

@app.get("/api/scan/progress")
def get_scan_progress_api():
    return {
        "is_indexing": _is_indexing,
        "progress": _scan_progress,
        "logs": _scan_logs[-30:]
    }

@app.post("/api/config/sources")
async def update_sources_api(req: Request):
    try:
        body = await req.json()
        new_path = body.get("path", "").strip()
        if not new_path:
            return {"status": "error", "message": "路径不能为空"}
        if not os.path.exists(new_path):
            return {"status": "error", "message": f"路径不存在: {new_path}"}

        result = config_io.upsert_source(CONFIG_FILE, new_path)
        if result == "exists":
            return {"status": "ok", "message": "该路径已在知识库列表中，无需重复添加"}
        return {"status": "ok", "message": f"成功关联知识目录: {new_path}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/api/delete_source")
async def delete_source_api(req: Request):
    try:
        body = await req.json()
        target_path = body.get("path", "").strip()
        if not target_path:
            return {"status": "error", "message": "路径不能为空"}

        config_io.remove_source(CONFIG_FILE, target_path)
        return {"status": "ok", "message": f"已成功移除知识目录: {target_path}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/api/ask_stream")
async def ask_stream_api(req: Request):
    body = await req.json()
    q = body.get("query", "")
    return StreamingResponse(engine.ask_stream(q), media_type="text/event-stream")

@app.get("/api/history")
def get_history_api():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []

@app.post("/api/history")
async def save_history_api(req: Request):
    try:
        data = await req.json()
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return {"status": "ok"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.delete("/api/history")
def clear_history_api():
    try:
        if os.path.exists(HISTORY_FILE):
            os.remove(HISTORY_FILE)
        return {"status": "ok"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

_catalog_cache = None
_catalog_mtime = 0

@app.get("/api/catalog")
def get_catalog_api():
    global _catalog_cache, _catalog_mtime
    docs_file = os.path.join(BASE_DIR, "brain_data", "documents.json")
    if not os.path.exists(docs_file):
        return {"total_files": 0, "total_chunks": 0, "categories": [], "ext_stats": {}}
    
    try:
        cur_mtime = os.path.getmtime(docs_file)
        if _catalog_cache is not None and cur_mtime == _catalog_mtime:
            return _catalog_cache

        with open(docs_file, "r", encoding="utf-8") as f:
            docs = json.load(f)

        files_map = {}
        ext_stats = {}

        for d in docs:
            src = d.get("source", "")
            fn = d.get("file_name", "")
            cat = d.get("category", "其它资料")
            if not fn:
                continue

            ext = os.path.splitext(fn)[1].lower().replace(".", "")
            if not ext:
                ext = "txt"
            ext_stats[ext] = ext_stats.get(ext, 0) + 1

            key = src if src else f"{cat}_{fn}"
            if key not in files_map:
                folder = os.path.basename(os.path.dirname(src)) if src else cat
                if not folder or folder == ".":
                    folder = cat
                files_map[key] = {
                    "name": fn,
                    "category": cat,
                    "folder": folder,
                    "ext": ext,
                    "source": src,
                    "chunks": 0
                }
            files_map[key]["chunks"] += 1

        cats_dict = {}
        for item in files_map.values():
            cat = item["category"]
            fld = item["folder"]
            if cat not in cats_dict:
                cats_dict[cat] = {
                    "category_name": cat,
                    "chunks_count": 0,
                    "files_count": 0,
                    "folders": {}
                }
            cats_dict[cat]["chunks_count"] += item["chunks"]
            cats_dict[cat]["files_count"] += 1

            if fld not in cats_dict[cat]["folders"]:
                cats_dict[cat]["folders"][fld] = []
            cats_dict[cat]["folders"][fld].append({
                "name": item["name"],
                "ext": item["ext"],
                "chunks": item["chunks"],
                "source": item["source"]
            })

        category_list = []
        for cat_name, cat_obj in cats_dict.items():
            folders_list = []
            for fld_name, f_list in cat_obj["folders"].items():
                folders_list.append({
                    "folder_name": fld_name,
                    "files_count": len(f_list),
                    "files": sorted(f_list, key=lambda x: x["name"])
                })
            category_list.append({
                "category_name": cat_name,
                "files_count": cat_obj["files_count"],
                "chunks_count": cat_obj["chunks_count"],
                "folders": sorted(folders_list, key=lambda x: x["folder_name"])
            })

        category_list.sort(key=lambda x: x["chunks_count"], reverse=True)

        res = {
            "total_files": len(files_map),
            "total_chunks": len(docs),
            "ext_stats": ext_stats,
            "categories": category_list
        }
        _catalog_cache = res
        _catalog_mtime = cur_mtime
        return res
    except Exception as e:
        return {"error": str(e), "categories": []}

if __name__ == "__main__":
    print("🚀 启动星空本地知识大脑 Web 服务 (V6 全功能交互版)...")
    print("🌐 本机浏览器请访问: http://localhost:8000")
    uvicorn.run(app, host="127.0.0.1", port=8000)
