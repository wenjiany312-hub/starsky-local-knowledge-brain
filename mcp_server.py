"""星空本地知识大脑 · 轻量标准本地 MCP Server (JSON-RPC 2.0 over stdio)。

安全与架构特点：
- 零重量级额外依赖，仅使用 Python 标准库与本仓库本地引擎模块。
- 同时兼容换行分隔 JSON-RPC 与 Content-Length 帧格式，适配 Antigravity / Claude Desktop / Codex / Cursor。
- 严格安全边界：仅访问当前数据目录内已入库的 SQLite 知识索引与本地便签，绝不读取 config.ini 密钥，绝不越权读取未入库文件路径。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import notes_store
from app_paths import get_db_file, get_docs_file
from vector_engine import KnowledgeEngine

SERVER_NAME = "starsky-local-knowledge-brain"
SERVER_VERSION = "0.7.2"  # Version also declared in pyproject.toml
PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "search_knowledge",
        "description": "在本地私有知识库中执行毫秒级纯本地检索，返回命中摘要、来源文件名、页码/画布/Sheet 定位与实测耗时（不调用外部模型）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "中文或英文检索关键词 / 问题"},
                "top_k": {"type": "integer", "description": "返回最大命中条数（默认 8，上限 30）", "default": 8},
                "folders": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：按目录名或分类名过滤检索范围",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_knowledge_catalog",
        "description": "列出本地知识库中已入库的文档清单、切片数与格式分布统计（可按后缀筛选）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ext": {"type": "string", "description": "可选：按文件后缀过滤，如 pdf / xmind / pptx / docx / xlsx / html"},
            },
        },
    },
    {
        "name": "read_document_chunks",
        "description": "读取指定已入库文档的原文切片与页码/画布/Sheet 定位（仅限已入库索引，不读取任意系统路径）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_name": {"type": "string", "description": "已入库文档的文件名，如 product_mindmap.xmind 或 quarterly_report_cn.pdf"},
                "limit": {"type": "integer", "description": "返回最大切片数（默认 20，上限 100）", "default": 20},
            },
            "required": ["file_name"],
        },
    },
    {
        "name": "list_sticky_notes",
        "description": "读取本地 SQLite 便签贴列表，支持按分类、标签或关键词筛选。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "可选：按分类筛选，如 运营思路 / 默认"},
                "tag": {"type": "string", "description": "可选：按标签筛选"},
                "query": {"type": "string", "description": "可选：按便签标题或正文关键词筛选"},
            },
        },
    },
    {
        "name": "save_sticky_note",
        "description": "将重要结论、摘要或摘录沉淀保存到本地 SQLite 便签贴中，供用户在星空知识大脑界面查看与导出。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "便签标题"},
                "content": {"type": "string", "description": "便签正文内容"},
                "category": {"type": "string", "description": "便签分类（默认 MCP摘录）", "default": "MCP摘录"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：标签数组",
                },
                "color": {
                    "type": "string",
                    "enum": ["amber", "sky", "sage", "slate"],
                    "description": "可选：色标（默认 sky）",
                    "default": "sky",
                },
                "source_ref": {
                    "type": "object",
                    "description": "可选：来源溯源信息 {file_name, location, source}",
                },
            },
            "required": ["title", "content"],
        },
    },
]

_engine: Optional[KnowledgeEngine] = None


def _get_engine() -> KnowledgeEngine:
    global _engine
    if _engine is None:
        _engine = KnowledgeEngine(auto_load=True)
    return _engine


def _tool_search_knowledge(args: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("参数 query 不能为空")
    top_k = max(1, min(int(args.get("top_k") or 8), 30))
    folders = args.get("folders") or []
    folder_set = {str(f).strip().lower() for f in folders if str(f).strip()} if isinstance(folders, list) else set()

    eng = _get_engine()
    raw = eng.search_local(query=query, top_k=top_k * 2 if folder_set else top_k, use_vector="auto")
    hits = raw.get("results") or []
    if folder_set:
        hits = [
            h
            for h in hits
            if str(h.get("category") or "").lower() in folder_set
            or any(f in str(h.get("source") or "").lower() for f in folder_set)
        ]
    hits = hits[:top_k]

    safe_results = [
        {
            "rank": idx,
            "file_name": h.get("file_name", ""),
            "category": h.get("category", ""),
            "location": h.get("location", ""),
            "score": h.get("score", 0.0),
            "snippet": h.get("snippet", ""),
            "matched_terms": h.get("matched_terms", []),
        }
        for idx, h in enumerate(hits, 1)
    ]
    return {
        "query": query,
        "search_ms": raw.get("search_ms", 0.0),
        "mode": raw.get("mode", "local_keyword"),
        "hit_count": len(safe_results),
        "results": safe_results,
    }


def _tool_list_knowledge_catalog(args: Dict[str, Any]) -> Dict[str, Any]:
    ext_filter = str(args.get("ext") or "").strip().lower().lstrip(".")
    db_file = get_db_file()
    files: List[Dict[str, Any]] = []
    ext_stats: Dict[str, int] = {}
    total_chunks = 0

    if db_file.exists():
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT file_name, category, ext, chunk_count, status, warning FROM files ORDER BY file_name ASC"
            ).fetchall()
            for r in rows:
                ext = (r["ext"] or "txt").lower()
                ext_stats[ext] = ext_stats.get(ext, 0) + 1
                if ext_filter and ext != ext_filter:
                    continue
                total_chunks += int(r["chunk_count"] or 0)
                files.append(
                    {
                        "file_name": r["file_name"],
                        "category": r["category"],
                        "ext": ext,
                        "chunks": int(r["chunk_count"] or 0),
                        "status": r["status"],
                        "warning": r["warning"] or "",
                    }
                )
        finally:
            conn.close()
    elif get_docs_file().exists():
        docs = json.loads(get_docs_file().read_text(encoding="utf-8"))
        by_name: Dict[str, Dict[str, Any]] = {}
        for d in docs:
            fn = d.get("file_name", "")
            if not fn:
                continue
            ext = os.path.splitext(fn)[1].lower().lstrip(".") or "txt"
            if fn not in by_name:
                ext_stats[ext] = ext_stats.get(ext, 0) + 1
                by_name[fn] = {
                    "file_name": fn,
                    "category": d.get("category", "知识库"),
                    "ext": ext,
                    "chunks": 0,
                    "status": "indexed",
                    "warning": "",
                }
            by_name[fn]["chunks"] += 1
        for item in sorted(by_name.values(), key=lambda x: x["file_name"]):
            if ext_filter and item["ext"] != ext_filter:
                continue
            total_chunks += item["chunks"]
            files.append(item)

    return {
        "total_files": len(files),
        "total_chunks": total_chunks,
        "ext_stats": ext_stats,
        "files": files,
    }


def _tool_read_document_chunks(args: Dict[str, Any]) -> Dict[str, Any]:
    raw_name = str(args.get("file_name") or "").strip()
    if not raw_name:
        raise ValueError("参数 file_name 不能为空")
    # 严格取文件名，禁止路径穿越
    safe_basename = os.path.basename(raw_name.replace("\\", "/"))
    limit = max(1, min(int(args.get("limit") or 20), 100))

    db_file = get_db_file()
    chunks: List[Dict[str, Any]] = []
    if db_file.exists():
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT chunk_index, location, category, content
                FROM chunks
                WHERE file_name = ?
                ORDER BY chunk_index ASC
                LIMIT ?
                """,
                (safe_basename, limit),
            ).fetchall()
            chunks = [
                {
                    "chunk_index": int(r["chunk_index"]),
                    "location": r["location"],
                    "category": r["category"],
                    "content": r["content"],
                }
                for r in rows
            ]
        finally:
            conn.close()
    elif get_docs_file().exists():
        docs = json.loads(get_docs_file().read_text(encoding="utf-8"))
        for d in docs:
            if d.get("file_name") == safe_basename:
                chunks.append(
                    {
                        "chunk_index": int(d.get("chunk_index", 0)),
                        "location": d.get("location", "正文"),
                        "category": d.get("category", ""),
                        "content": d.get("content", ""),
                    }
                )
                if len(chunks) >= limit:
                    break

    return {
        "file_name": safe_basename,
        "returned_chunks": len(chunks),
        "chunks": chunks,
    }


def _tool_list_sticky_notes(args: Dict[str, Any]) -> Dict[str, Any]:
    category = str(args.get("category") or "")
    tag = str(args.get("tag") or "")
    query = str(args.get("query") or "")
    notes = notes_store.list_notes(category=category, tag=tag, q=query)
    return {"total": len(notes), "notes": notes}


def _tool_save_sticky_note(args: Dict[str, Any]) -> Dict[str, Any]:
    title = str(args.get("title") or "").strip()
    content = str(args.get("content") or "").strip()
    if not title and not content:
        raise ValueError("title 与 content 不能同时为空")
    note = notes_store.create_note(
        {
            "title": title,
            "content": content,
            "category": str(args.get("category") or "MCP摘录"),
            "tags": args.get("tags") or ["MCP"],
            "color": str(args.get("color") or "sky"),
            "source_ref": args.get("source_ref") or {},
        }
    )
    return {"status": "ok", "note": note}


TOOL_HANDLERS = {
    "search_knowledge": _tool_search_knowledge,
    "list_knowledge_catalog": _tool_list_knowledge_catalog,
    "read_document_chunks": _tool_read_document_chunks,
    "list_sticky_notes": _tool_list_sticky_notes,
    "save_sticky_note": _tool_save_sticky_note,
}


def handle_rpc_request(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理单条 MCP JSON-RPC 2.0 消息；通知类消息返回 None。"""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    # JSON-RPC Notification（无 id 或 notifications/*）：无需响应
    if req_id is None and (not method or str(method).startswith("notifications/")):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            arguments = {}
        handler = TOOL_HANDLERS.get(tool_name)
        if not handler:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }
        try:
            res_obj = handler(arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res_obj, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(e)}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_next_message(stdin_buf) -> Tuple[Optional[Dict[str, Any]], str]:
    """同时兼容换行分隔 JSON-RPC 与 Content-Length 头部帧。返回 (parsed_msg, framing_mode)。"""
    while True:
        first_line = stdin_buf.readline()
        if not first_line:
            return None, "jsonl"
        stripped = first_line.strip()
        if not stripped:
            continue

        # 情况 1：Content-Length 帧模式
        if stripped.lower().startswith(b"content-length:"):
            content_len = int(stripped.split(b":", 1)[1].strip())
            # 读完剩余 header 直到空行
            while True:
                hdr = stdin_buf.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin_buf.read(content_len)
            if not body:
                return None, "content-length"
            return json.loads(body.decode("utf-8")), "content-length"

        # 情况 2：标准换行分隔 JSON-RPC
        return json.loads(stripped.decode("utf-8")), "jsonl"


def _write_message(stdout_buf, resp: Dict[str, Any], framing: str) -> None:
    raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stdout_buf.write(header + raw)
    else:
        stdout_buf.write(raw + b"\n")
    stdout_buf.flush()


def serve_stdio() -> int:
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    while True:
        try:
            msg, framing = _read_next_message(stdin_buf)
        except Exception as e:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}}
            _write_message(stdout_buf, err, "jsonl")
            continue

        if msg is None:
            break

        resp = handle_rpc_request(msg)
        if resp is not None:
            _write_message(stdout_buf, resp, framing)
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
