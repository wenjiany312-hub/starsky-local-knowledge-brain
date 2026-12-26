"""星空本地知识大脑 · 纯本地极速检索 + 可选向量 RRF 混合检索引擎 + 可控 AI 流式整理。"""
from __future__ import annotations

import hashlib
import threading
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

import numpy as np

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import config_io
import model_adapter
from app_paths import (
    get_db_file,
    get_docs_file,
    get_model_cache_dir,
    get_vectors_file,
)
from indexer import MAX_JSON_CHUNKS, extract_query_terms, tokenize_for_fts
from security_utils import DEFAULT_KNOWLEDGE_EXTENSIONS, OPTIONAL_DEV_EXTENSIONS

MODEL_NAME = "BAAI/bge-small-zh-v1.5"

PRIMARY_KNOWLEDGE_EXTS = {".pdf", ".docx", ".pptx", ".md", ".xmind"}
SECONDARY_KNOWLEDGE_EXTS = {".xlsx", ".xls", ".html", ".htm", ".txt", ".csv"}
HEX_NOISE_RE = re.compile(
    r"\b(?:sha(?:256|512|1):[0-9a-f]{16,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,})\b",
    re.IGNORECASE,
)


def _get_file_ext(file_name: str, source: str = "") -> str:
    ext = os.path.splitext(file_name or "")[1].lower()
    if not ext and source:
        ext = os.path.splitext(source)[1].lower()
    return ext


def _is_dev_extension(file_name: str, source: str = "") -> bool:
    return _get_file_ext(file_name, source) in OPTIONAL_DEV_EXTENSIONS


def _compute_quality_multiplier(file_name: str, content: str, source: str = "") -> float:
    """按文档类型与内容信噪比计算质量加权系数：人类知识文档优先，JSON/YAML 与高密度哈希碎片显著降权。"""
    ext = _get_file_ext(file_name, source)
    if ext in PRIMARY_KNOWLEDGE_EXTS:
        mult = 1.16
    elif ext in SECONDARY_KNOWLEDGE_EXTS:
        mult = 1.08
    elif ext in OPTIONAL_DEV_EXTENSIONS:
        mult = 0.55
    else:
        mult = 0.95

    text = (content or "").strip()
    if len(text) >= 24:
        hex_chars = sum(len(m.group(0)) for m in HEX_NOISE_RE.finditer(text))
        if hex_chars > 0:
            ratio = hex_chars / max(1, len(text))
            if ratio >= 0.35:
                mult *= 0.32
            elif ratio >= 0.18:
                mult *= 0.60
    return mult


def load_config():
    return config_io.load_config()


def is_local_embed_model_cached() -> bool:
    cache_dir = get_model_cache_dir()
    if not cache_dir.exists():
        return False
    for p in cache_dir.rglob("*.onnx"):
        if p.is_file() and p.stat().st_size > 1024 * 1024:
            return True
    return False


def load_embed_model(allow_download: bool = True):
    """载入本地向量模型；离线模式下禁止下载。"""
    cache_dir = str(get_model_cache_dir())
    if not allow_download and not is_local_embed_model_cached():
        raise RuntimeError("当前为严格离线模式，且本地尚未缓存向量模型。")
    from fastembed import TextEmbedding

    try:
        return TextEmbedding(MODEL_NAME, cache_dir=cache_dir, local_files_only=not allow_download)
    except TypeError:
        return TextEmbedding(MODEL_NAME, cache_dir=cache_dir)
    except Exception as e:
        raise RuntimeError(
            "本地向量模型尚未就绪或下载失败。纯本地关键词直搜不受影响；如需语义混合检索，请在联网时运行模型预下载。"
            f" 详情: {e}"
        ) from e


def _normalize_scope_paths(scope_paths: Optional[List[str]]) -> List[str]:
    if not scope_paths:
        return []
    out: List[str] = []
    for p in scope_paths:
        s = (p or "").strip()
        if s:
            out.append(os.path.normcase(os.path.abspath(s)))
    return out


def _matches_scope(file_path: str, norm_scopes: set[str]) -> bool:
    if not norm_scopes:
        return True
    fp = os.path.normcase(os.path.abspath(file_path))
    # Check ancestors once instead of scanning thousands of selected paths per hit.
    while fp not in norm_scopes:
        parent = os.path.dirname(fp)
        if parent == fp:
            return False
        fp = parent
    return True


def _make_snippet(content: str, terms: List[str], max_len: int = 260) -> str:
    clean = re.sub(r"\s+", " ", (content or "").strip())
    if len(clean) <= max_len:
        return clean

    lower = clean.lower()
    best_pos = -1
    for t in terms:
        pos = lower.find(t.lower())
        if pos != -1 and (best_pos == -1 or pos < best_pos):
            best_pos = pos

    if best_pos == -1:
        return clean[:max_len].rstrip() + "…"

    start = max(0, best_pos - 60)
    end = min(len(clean), start + max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return f"{prefix}{clean[start:end].strip()}{suffix}"


ZH_MULTI_STOPWORDS = sorted(
    [
        "怎样才能", "怎么才能", "分析一下", "总结一下", "介绍一下", "说明一下",
        "如何", "怎么", "怎样", "怎么样", "什么", "哪些", "哪个", "为什么", "为何",
        "请问", "帮我", "帮忙", "一下", "一个", "一些", "可以", "能否", "能不能",
        "是否", "进行", "这个", "那个", "这些", "那些", "关于", "以及", "或者",
        "还有", "应该", "需要", "到底", "究竟", "有没有", "给我", "告诉我",
    ],
    key=len,
    reverse=True,
)
ZH_SINGLE_STOPCHARS = set("的了吗呢啊吧呀哦嗯嘛么？?!！。，,、：:；;（）()【】[]《》\"'“”‘’")
ZH_STOPWORD_SPLIT_RE = re.compile(
    "|".join(re.escape(w) for w in ZH_MULTI_STOPWORDS)
    + r"|["
    + re.escape("".join(sorted(ZH_SINGLE_STOPCHARS)))
    + r"\s]+"
)


def _configure_sqlite_read_conn(conn: sqlite3.Connection) -> None:
    """为只读检索连接启用轻量内存缓存与内存临时表，显著加速百万切片级 FTS5 排序。"""
    try:
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute("PRAGMA cache_size = -32000;")
    except Exception:
        pass


def _extract_core_fts_tokens(query: str) -> Tuple[List[str], List[str]]:
    """过滤中文提问停用词，先切分实词短语再提取 FTS5 核心词元。

    例如：「亚马逊如何选品」 -> 实词段 ["亚马逊", "选品"] -> 核心词元 ["亚马", "马逊", "选品"]。
    彻底避免停用词「如何」及跨边界伪 bigram（如「逊如」「何选」）触发全库大扫描。
    """
    raw = (query or "").strip()
    if not raw:
        return [], []

    clean_segments = [seg.strip() for seg in ZH_STOPWORD_SPLIT_RE.split(raw) if seg.strip()]
    multi_tokens: List[str] = []
    single_tokens: List[str] = []

    for seg in clean_segments:
        toks = [t for t in tokenize_for_fts(seg).split() if t]
        for t in toks:
            if len(t) >= 2:
                multi_tokens.append(t)
            else:
                single_tokens.append(t)

    core = list(dict.fromkeys(multi_tokens)) if multi_tokens else list(dict.fromkeys(single_tokens))
    # 若整个查询全部为停用词（如只搜「如何」），回落至原始分词
    if not core:
        orig_toks = [t for t in tokenize_for_fts(raw).split() if t]
        orig_multi = [t for t in orig_toks if len(t) >= 2]
        core = list(dict.fromkeys(orig_multi if orig_multi else orig_toks))
        clean_segments = [raw]

    return core[:24], list(dict.fromkeys(clean_segments))


def _escape_fts_token(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def _build_fts_match_plan(query: str) -> Dict[str, Any]:
    """构造两段式 FTS5 查询计划：AND 精准交集优先，不足再回落去停用词后的实词 OR。"""
    core_tokens, clean_segments = _extract_core_fts_tokens(query)
    if not core_tokens:
        return {
            "core_tokens": [],
            "clean_segments": [],
            "and_expr": "",
            "or_expr": "",
        }
    escaped = [_escape_fts_token(t) for t in core_tokens]
    # AND 交集最多取前 10 个核心实词词元，防止超长问句过度约束
    and_tokens = escaped[:10]
    and_expr = " AND ".join(and_tokens)
    or_expr = " OR ".join(escaped)
    return {
        "core_tokens": core_tokens,
        "clean_segments": clean_segments,
        "and_expr": and_expr,
        "or_expr": or_expr,
    }


def _build_fts_match_expr(query: str) -> str:
    """将用户查询构造为去停用词后的 FTS5 MATCH 表达式（优先 AND 精准交集）。"""
    plan = _build_fts_match_plan(query)
    return plan["and_expr"] or plan["or_expr"]


def _normalize_chat_history(
    history: Optional[List[Dict[str, Any]]],
    max_turns: int = 8,
    max_total_chars: int = 8000,
) -> List[Dict[str, str]]:
    """规范化并按字符预算裁剪多轮对话历史（最多保留最近 max_turns 轮 user/assistant 消息）。"""
    if not history or not isinstance(history, list):
        return []

    raw_msgs: List[Dict[str, str]] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role in {"user", "assistant"}:
            content = str(item.get("content") or "").strip()
            if content:
                raw_msgs.append({"role": role, "content": content})
        elif "query" in item or "answer" in item:
            q_txt = str(item.get("query") or "").strip()
            a_txt = str(item.get("answer") or "").strip()
            if q_txt:
                raw_msgs.append({"role": "user", "content": q_txt})
            if a_txt:
                raw_msgs.append({"role": "assistant", "content": a_txt})

    if not raw_msgs:
        return []

    max_msgs = max(2, int(max_turns) * 2)
    recent = raw_msgs[-max_msgs:]

    # 从最新往旧累计字符预算，保证最新一轮报告与提问保留最完整
    budget = max(600, int(max_total_chars))
    per_msg_cap = min(2800, max(600, budget // 2))
    selected_rev: List[Dict[str, str]] = []
    used = 0
    for msg in reversed(recent):
        content = msg["content"]
        if len(content) > per_msg_cap:
            content = content[: per_msg_cap - 1].rstrip() + "…"
        remain = budget - used
        if remain < 120:
            break
        if len(content) > remain:
            content = content[: remain - 1].rstrip() + "…"
        selected_rev.append({"role": msg["role"], "content": content})
        used += len(content)

    selected_rev.reverse()
    return selected_rev


class KnowledgeEngine:
    def __init__(self, auto_load: bool = True):
        self._reload_lock = threading.RLock()
        self.config = load_config()
        self.embed_model = None
        self.vectors: Optional[np.ndarray] = None
        self.documents: List[Dict[str, Any]] = []
        self._last_loaded_mtime: float = 0.0
        self._last_loaded_dir: str = ""
        if auto_load:
            self.load()

    def load(self) -> None:
        docs_file = get_docs_file()
        vec_file = get_vectors_file()
        db_file = get_db_file()
        self._last_loaded_dir = str(docs_file.parent)

        self.vectors = None
        self.documents = []
        # 大库只更新 SQLite，磁盘上可能仍有旧版的小库 JSON 和向量。
        if db_file.exists() and docs_file.exists():
            if self.get_index_stats()["total_chunks"] > MAX_JSON_CHUNKS:
                self._last_loaded_mtime = docs_file.stat().st_mtime
                return

        # 当 documents.json 超过 30MB 时（如十万级文档扫描），绝不把巨型 JSON 同步读入内存，
        # 防止启动超时或 OOM；纯 SQLite FTS5 毫秒直搜零内存负担。
        max_json_bytes = 30 * 1024 * 1024
        should_load_json = False
        if docs_file.exists():
            try:
                sz = docs_file.stat().st_size
                if sz <= max_json_bytes:
                    should_load_json = True
                else:
                    print(f"[INFO] documents.json 体积较大 ({sz / (1024 * 1024):.1f} MB)，已切换为纯 SQLite 按需检索模式以保证秒级启动。")
            except OSError:
                should_load_json = False

        if should_load_json:
            try:
                with open(docs_file, "r", encoding="utf-8") as f:
                    self.documents = json.load(f)
                self._last_loaded_mtime = docs_file.stat().st_mtime
            except Exception as e:
                print(f"[WARN] 加载 documents.json 失败: {e}")
                self.documents = []
        else:
            self.documents = []
            try:
                self._last_loaded_mtime = docs_file.stat().st_mtime if docs_file.exists() else 0.0
            except OSError:
                self._last_loaded_mtime = 0.0

        if self.documents and vec_file.exists():
            try:
                self.vectors = np.load(str(vec_file))
            except Exception as e:
                print(f"[WARN] 加载 vectors.npy 失败: {e}")

    def _check_and_reload(self) -> None:
        # Parallel tabs share the cached index, but each query opens its own SQL reader.
        with self._reload_lock:
            self._reload_if_changed()

    def _reload_if_changed(self) -> None:
        docs_file = get_docs_file()
        vec_file = get_vectors_file()
        db_file = get_db_file()
        cur_dir = str(docs_file.parent)
        if cur_dir != self._last_loaded_dir:
            self.load()
            return
        if db_file.exists() and not vec_file.exists():
            # SQLite-only 模式下无需每次重载 documents.json
            return
        if docs_file.exists():
            try:
                mtime = docs_file.stat().st_mtime
                if mtime > self._last_loaded_mtime:
                    self.load()
            except OSError:
                pass
        elif self.documents:
            self.documents = []
            self.vectors = None

    def get_index_stats(self, *, strict: bool = False) -> Dict[str, Any]:
        db_file = get_db_file()
        total_files = 0
        total_chunks = 0
        warnings: List[Dict[str, str]] = []
        if db_file.exists():
            try:
                st_db = db_file.stat()
                cache_key = (str(db_file), st_db.st_mtime_ns, st_db.st_size)
                cached = getattr(self, "_stats_cache", None)
                if cached and cached.get("key") == cache_key:
                    total_files = cached["total_files"]
                    total_chunks = cached["total_chunks"]
                    warnings = cached["warnings"]
                else:
                    conn = sqlite3.connect(str(db_file), timeout=2.0)
                    conn.row_factory = sqlite3.Row
                    _configure_sqlite_read_conn(conn)
                    try:
                        # 直接从 files 表汇总 chunk_count，避免对百万行 chunks 表全表扫描
                        row = conn.execute(
                            "SELECT COUNT(*) AS cnt, COALESCE(SUM(chunk_count), 0) AS chunks FROM files"
                        ).fetchone()
                        total_files = int(row["cnt"]) if row else 0
                        total_chunks = int(row["chunks"]) if row else 0
                        w_rows = conn.execute(
                            "SELECT file_name, file_path, warning FROM files WHERE warning != '' LIMIT 200"
                        ).fetchall()
                        warnings = [
                            {"file_name": r["file_name"], "source": r["file_path"], "warning": r["warning"]}
                            for r in w_rows
                        ]
                        self._stats_cache = {
                            "key": cache_key,
                            "total_files": total_files,
                            "total_chunks": total_chunks,
                            "warnings": warnings,
                        }
                    finally:
                        conn.close()
            except Exception:
                if strict:
                    raise
        else:
            self._check_and_reload()
            total_chunks = len(self.documents)
            if self.documents:
                total_files = len({d.get("source", d.get("file_name", "")) for d in self.documents})

        has_vectors = self.vectors is not None and len(self.vectors) > 0
        matrix_shape = list(self.vectors.shape) if has_vectors else [0, 0]
        # 冷启动只探测可用矩阵的形状，避免在系统信息请求中读入整份向量。
        if not has_vectors and not self._last_loaded_dir and 0 < total_chunks <= MAX_JSON_CHUNKS:
            docs_file, vec_file = get_docs_file(), get_vectors_file()
            try:
                if vec_file.exists() and 0 < docs_file.stat().st_size <= 30 * 1024 * 1024:
                    shape = np.load(str(vec_file), mmap_mode="r").shape
                    if len(shape) == 2 and shape[0] == total_chunks:
                        has_vectors, matrix_shape = True, list(shape)
            except (OSError, ValueError, EOFError):
                pass
        return {
            "has_index": total_chunks > 0 or total_files > 0 or len(self.documents) > 0,
            "total_files": total_files,
            "total_chunks": total_chunks if total_chunks > 0 else len(self.documents),
            "vector_ready": has_vectors,
            "embed_model_cached": is_local_embed_model_cached(),
            "embed_model_loaded": self.embed_model is not None,
            "matrix_shape": matrix_shape,
            "warnings": warnings,
        }

    def _keyword_search_sqlite(
        self,
        query: str,
        terms: List[str],
        norm_scopes: set[str],
        limit: int = 40,
        include_dev_formats: bool = True,
        target_files: int = 0,
        total_chunks_hint: int = 0,
        fast_page: bool = False,
    ) -> Tuple[List[Dict[str, Any]], str]:
        db_file = get_db_file()
        if not db_file.exists():
            return (
                self._keyword_search_memory(
                    query, terms, norm_scopes, limit=limit, include_dev_formats=include_dev_formats
                ),
                "memory",
            )

        plan = _build_fts_match_plan(query)
        core_tokens = plan["core_tokens"]
        and_expr = plan["and_expr"]
        or_expr = plan["or_expr"]

        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        _configure_sqlite_read_conn(conn)
        candidates: List[Dict[str, Any]] = []
        seen_ids = set()
        seen_files = set()
        strategy = "fts_and"
        dev_filter_c = (
            ""
            if include_dev_formats
            else " AND lower(c.file_name) NOT LIKE '%.json' AND lower(c.file_name) NOT LIKE '%.yaml' AND lower(c.file_name) NOT LIKE '%.jsonl'"
        )
        dev_filter_plain = (
            ""
            if include_dev_formats
            else " AND lower(file_name) NOT LIKE '%.json' AND lower(file_name) NOT LIKE '%.yaml' AND lower(file_name) NOT LIKE '%.jsonl'"
        )

        def _collect_rows(rows) -> int:
            added = 0
            for r in rows:
                cid = int(r["id"])
                if cid in seen_ids:
                    continue
                fp = r["file_path"]
                if not _matches_scope(fp, norm_scopes):
                    continue
                if not include_dev_formats and _is_dev_extension(r["file_name"], fp):
                    continue
                seen_ids.add(cid)
                seen_files.add(os.path.normcase(os.path.abspath(fp)) if fp else str(r["file_name"]).lower())
                candidates.append(
                    {
                        "chunk_id": cid,
                        "source": fp,
                        "file_name": r["file_name"],
                        "category": r["category"],
                        "location": r["location"],
                        "chunk_index": int(r["chunk_index"]),
                        "content": r["content"],
                        "bm25": float(r["rank_score"]) if "rank_score" in r.keys() else 0.0,
                    }
                )
                added += 1
            return added

        def _enough_candidates() -> bool:
            if target_files > 0:
                return len(seen_files) >= target_files
            return len(candidates) >= limit

        # 候选上限：有目录范围过滤时适度放宽，无范围时严格收紧以保证百万行毫秒响应
        internal_limit = min(max(limit * 4, 160), 360) if norm_scopes else min(max(limit * 2, 160), 240)
        fts_sql = f"""
            SELECT c.id, c.file_path, c.file_name, c.category, c.location, c.chunk_index, c.content,
                   bm25(chunks_fts) AS rank_score
            FROM chunks_fts
            JOIN chunks c ON c.id = chunks_fts.rowid
            WHERE chunks_fts MATCH ?{dev_filter_c}
            ORDER BY rank_score ASC, c.id ASC
            LIMIT ?
        """

        if fast_page:
            # Wide terms can match millions of rows. Leave global BM25 sorting
            # to normal search, rerank only a bounded prefix in paged browsing.
            fts_sql = f"""
                SELECT c.id,c.file_path,c.file_name,c.category,c.location,c.chunk_index,c.content
                FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid
                WHERE chunks_fts MATCH ?{dev_filter_c}
                ORDER BY chunks_fts.rowid LIMIT ?
            """
        try:
            # 阶段 1：去停用词后的实词 AND 精准交集直搜（倒排表交集，百万切片毫秒级）
            stage1_hits = 0
            if and_expr:
                rows = conn.execute(fts_sql, (and_expr, internal_limit)).fetchall()
                stage1_hits = _collect_rows(rows)
                strategy = "fts_single" if len(core_tokens) <= 1 else "fts_and"

            # 阶段 2：仅当 AND 精准交集不足目标篇数且存在多个实词时，回落到去停用词后的实词 OR 补齐
            if not _enough_candidates() and or_expr and or_expr != and_expr:
                rows_or = conn.execute(fts_sql, (or_expr, internal_limit)).fetchall()
                stage2_hits = _collect_rows(rows_or)
                if stage2_hits > 0:
                    strategy = "fts_and_or" if stage1_hits > 0 else "fts_or"

            # 阶段 3：精确子串兜底——大库（>5万切片）仅在 FTS5 零命中时才触发，彻底杜绝全表 LIKE 扫爆数百万行
            allow_like = len(candidates) == 0 or (
                total_chunks_hint > 0 and total_chunks_hint <= 50000 and len(candidates) < min(limit, 8)
            )
            if allow_like and terms and not (fast_page and norm_scopes and and_expr):
                # 优先使用去停用词后的最长实词做 LIKE 兜底，避免拿整句含“如何”的长问句全表空扫
                clean_segs = plan["clean_segments"] or terms
                like_seed = max(clean_segs, key=len) if clean_segs else terms[0]
                like_term = f"%{like_seed}%"
                rows_like = conn.execute(
                    f"""
                    SELECT id, file_path, file_name, category, location, chunk_index, content
                    FROM chunks
                    WHERE (content LIKE ? OR file_name LIKE ? OR location LIKE ?){dev_filter_plain}
                    LIMIT ?
                    """,
                    (like_term, like_term, like_term, min(max(limit * 2, 60), 120)),
                ).fetchall()
                like_added = _collect_rows(rows_like)
                if like_added > 0 and stage1_hits == 0:
                    strategy = "like_fallback"
        finally:
            conn.close()

        return self._rerank_keyword_candidates(candidates, query, terms)[:limit], strategy

    def _keyword_search_memory(
        self,
        query: str,
        terms: List[str],
        norm_scopes: set[str],
        limit: int = 40,
        include_dev_formats: bool = True,
    ) -> List[Dict[str, Any]]:
        candidates: List[Dict[str, Any]] = []
        q_lower = query.lower()
        for idx, d in enumerate(self.documents):
            src = d.get("source", "")
            fn = d.get("file_name", "")
            if not _matches_scope(src, norm_scopes):
                continue
            if not include_dev_formats and _is_dev_extension(fn, src):
                continue
            hay = f"{fn} {d.get('location', '')} {d.get('content', '')}".lower()
            if q_lower in hay or any(t.lower() in hay for t in terms):
                candidates.append(
                    {
                        "chunk_id": int(d.get("chunk_id", idx + 1)),
                        "source": src,
                        "file_name": fn,
                        "category": d.get("category", ""),
                        "location": d.get("location", "正文"),
                        "chunk_index": int(d.get("chunk_index", 0)),
                        "content": d.get("content", ""),
                        "bm25": 0.0,
                    }
                )
        return self._rerank_keyword_candidates(candidates, query, terms)[:limit]

    @staticmethod
    def _rerank_keyword_candidates(
        candidates: List[Dict[str, Any]],
        query: str,
        terms: List[str],
    ) -> List[Dict[str, Any]]:
        q_lower = query.strip().lower()
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for item in candidates:
            content = item.get("content", "")
            fn = item.get("file_name", "")
            loc = item.get("location", "")
            src = item.get("source", "")
            c_low = content.lower()
            f_low = fn.lower()
            l_low = loc.lower()

            exact_hits = c_low.count(q_lower) if q_lower else 0
            title_hit = 1.0 if (q_lower and (q_lower in f_low or q_lower in l_low)) else 0.0

            matched_terms: List[str] = []
            term_hits = 0
            for t in terms:
                tl = t.lower()
                cnt = c_low.count(tl) + f_low.count(tl) * 2 + l_low.count(tl)
                if cnt > 0:
                    matched_terms.append(t)
                    term_hits += min(cnt, 8)

            # 过滤掉纯 CJK 单字噪声误命中（当存在长度>=2的关键词且完全未命中且无精确子串时）
            if not matched_terms and exact_hits == 0:
                bm25_boost = max(0.0, -float(item.get("bm25", 0.0)))
                if bm25_boost <= 0.01:
                    continue
                base_score = min(0.55, 0.25 + bm25_boost * 0.03)
            else:
                coverage = len(matched_terms) / max(1, len(terms))
                bm25_pos = max(0.0, -float(item.get("bm25", 0.0)))
                raw = exact_hits * 3.0 + title_hit * 2.5 + coverage * 4.0 + term_hits * 0.35 + min(bm25_pos, 10.0) * 0.15
                base_score = min(0.95, 0.35 + raw / (raw + 3.0) * 0.60)

            q_mult = _compute_quality_multiplier(fn, content, src)
            score = round(max(0.05, min(0.99, base_score * q_mult)), 4)

            enriched = dict(item)
            enriched["score"] = score
            enriched["quality_weight"] = round(q_mult, 3)
            enriched["matched_terms"] = matched_terms or ([query.strip()] if exact_hits > 0 else [])
            scored.append((score, enriched))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [x[1] for x in scored]

    def _vector_search(
        self,
        query: str,
        norm_scopes: set[str],
        top_k: int = 30,
        include_dev_formats: bool = True,
    ) -> List[Dict[str, Any]]:
        if self.vectors is None or len(self.documents) == 0 or self.embed_model is None:
            return []
        q_emb = list(self.embed_model.embed([query]))[0]
        q_vec = np.array(q_emb, dtype=np.float32)

        valid_len = min(len(self.vectors), len(self.documents))
        if valid_len == 0:
            return []

        sub_vectors = self.vectors[:valid_len]
        v_norms = np.linalg.norm(sub_vectors, axis=1)
        q_norm = np.linalg.norm(q_vec)
        sims = np.dot(sub_vectors, q_vec) / (v_norms * q_norm + 1e-9)

        top_indices = np.argsort(sims)[::-1][: max(top_k * 4, 120)]
        results: List[Dict[str, Any]] = []
        for idx in top_indices:
            doc = self.documents[int(idx)]
            src = doc.get("source", "")
            fn = doc.get("file_name", "")
            if not _matches_scope(src, norm_scopes):
                continue
            if not include_dev_formats and _is_dev_extension(fn, src):
                continue
            item = dict(doc)
            q_mult = _compute_quality_multiplier(fn, doc.get("content", ""), src)
            item["score"] = round(max(0.05, min(0.99, float(sims[int(idx)]) * q_mult)), 4)
            results.append(item)
            if len(results) >= top_k:
                break
        results.sort(key=lambda x: x["score"], reverse=True)
        return results

    def browse(self, *, query, scope_paths, dedupe_by_file, top_k=18, cursor=None,
               use_vector="auto", include_dev_formats=None):
        """Rank the first screen normally, then seek through the matching postings.

        Never use the reranker pool as a hit count. A lookahead proves there is
        another distinct result. Continuations recheck the query and index.
        """
        started = time.perf_counter()
        size = min(50, max(1, int(top_k)))
        path = get_db_file()
        if not path.exists() or not query.strip():
            result = self.search_local(query, top_k=size, scope_paths=scope_paths,
                                       dedupe_by_file=dedupe_by_file, use_vector=use_vector,
                                       include_dev_formats=include_dev_formats)
            result.update(cursor=None, legacy_index=bool(result["results"]))
            return result
        scopes = set(_normalize_scope_paths(scope_paths))
        dev = config_io.is_dev_formats_enabled() if include_dev_formats is None else include_dev_formats
        stat = path.stat()
        signature = hashlib.sha256(json.dumps(
            [query, sorted(scopes), dedupe_by_file, dev, stat.st_mtime_ns, stat.st_size]
        ).encode()).hexdigest()
        if cursor and cursor.get("signature") != signature:
            raise ValueError("索引或搜索范围已变，请重新搜索")
        key = "source" if dedupe_by_file else "chunk_id"
        plan = _build_fts_match_plan(query)
        terms = plan["clean_segments"] or extract_query_terms(query)
        if not cursor:
            result = self.search_local(query, top_k=size, scope_paths=scope_paths, use_vector=use_vector,
                                       dedupe_by_file=dedupe_by_file, include_dev_formats=dev, paged=True)
            seen = {item[key] for item in result["results"]}
            after = 0
            strategy = result["fts_strategy"]
        else:
            seen = set(cursor["seen"])
            after = int(cursor["after"])
            strategy = cursor["strategy"]
            result = {"query": query, "dedupe_by_file": dedupe_by_file, "results": [],
                      "fts_strategy": strategy, "include_dev_formats": dev}
        items = result["results"]
        result["cursor"] = None
        expr = plan["or_expr"] if strategy in ("fts_and_or", "fts_or") else plan["and_expr"]
        if strategy == "like_fallback" or not expr:
            seed = max(terms, key=len, default=query)
            sql = """SELECT id,file_path,file_name FROM chunks WHERE id > ?
                     AND (content LIKE ? OR file_name LIKE ? OR location LIKE ?) ORDER BY id"""
            params = (after, *([f"%{seed}%"] * 3))
        else:
            sql = """SELECT c.id,c.file_path,c.file_name FROM chunks_fts
                     JOIN chunks c ON c.id=chunks_fts.rowid
                     WHERE chunks_fts MATCH ? AND chunks_fts.rowid > ? ORDER BY chunks_fts.rowid"""
            params = (expr, after)

        conn = sqlite3.connect(str(path), timeout=3)
        conn.row_factory = sqlite3.Row
        try:
            # File selections from the tree have exact index paths. Restrict
            # the FTS rowid interval before scanning a very common term.
            if expr and strategy != "like_fallback" and len(scope_paths) == 1:
                lo, hi = conn.execute("SELECT min(id),max(id) FROM chunks WHERE file_path=?",
                                      (scope_paths[0],)).fetchone()
                if lo is not None:
                    sql = sql.replace("ORDER BY chunks_fts.rowid", "AND chunks_fts.rowid <= ? ORDER BY chunks_fts.rowid")
                    params = (expr, max(after, lo - 1), hi)
            for row in conn.execute(sql, params):
                cid, source, name = row
                identity = source if dedupe_by_file else cid
                if identity in seen or not _matches_scope(source, scopes) or (not dev and _is_dev_extension(name, source)):
                    continue
                if len(items) == size:
                    result["cursor"] = {"after": cid - 1, "signature": signature,
                                        "seen": sorted(seen), "strategy": strategy}
                    break
                detail = conn.execute("SELECT category,location,content,chunk_index FROM chunks WHERE id=?", (cid,)).fetchone()
                seen.add(identity)
                content = detail["content"]
                matched = [term for term in terms if term.lower() in content.lower()]
                items.append(dict(detail, rank=len(seen), chunk_id=cid, source=source, file_name=name,
                                  ext=_get_file_ext(name, source).lstrip("."), matched_terms=matched,
                                  snippet=_make_snippet(content, matched or terms), match_mode="index_order",
                                  extra_hits=[], hit_count=1))
        finally:
            conn.close()
        result["search_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return result

    def search_local(
        self,
        query: str,
        top_k: int = 12,
        scope_paths: Optional[List[str]] = None,
        use_vector: str = "auto",
        dedupe_by_file: bool = True,
        include_dev_formats: Optional[bool] = None,
        paged: bool = False,
    ) -> Dict[str, Any]:
        """纯本地极速检索（完全不调用外部 LLM）：支持按文件去重聚合、质量加权与可选本地向量 RRF 融合。"""
        t0 = time.perf_counter()
        self._check_and_reload()
        q = (query or "").strip()
        top_k = max(1, min(int(top_k or 12), 50))
        norm_scopes = set(_normalize_scope_paths(scope_paths))
        fts_plan = _build_fts_match_plan(q)
        raw_terms = extract_query_terms(q)
        # 优先把去停用词后的实词段放前面用于高亮与加权，避免「如何」抢占匹配与摘要位置
        clean_segs = [s for s in fts_plan["clean_segments"] if s]
        terms = list(dict.fromkeys(clean_segs + [t for t in raw_terms if t not in ZH_MULTI_STOPWORDS]))
        if not terms:
            terms = raw_terms
        effective_include_dev = (
            config_io.is_dev_formats_enabled()
            if include_dev_formats is None
            else bool(include_dev_formats)
        )

        stats = self.get_index_stats(strict=True)
        if not q or not stats["has_index"]:
            return {
                "query": q,
                "results": [],
                "search_ms": round((time.perf_counter() - t0) * 1000, 2),
                "mode": "local_keyword",
                "fts_strategy": "none",
                "core_terms": clean_segs,
                "dedupe_by_file": bool(dedupe_by_file),
                "include_dev_formats": effective_include_dev,
                "raw_hit_count": 0,
                "total_indexed_files": stats["total_files"],
                "total_indexed_chunks": stats["total_chunks"],
            }

        fetch_limit = max(top_k * 6, 80) if dedupe_by_file else max(top_k * 2, 24)
        kw_results, fts_strategy = self._keyword_search_sqlite(
            q,
            terms,
            norm_scopes,
            limit=fetch_limit,
            include_dev_formats=effective_include_dev,
            target_files=top_k if dedupe_by_file else 0,
            total_chunks_hint=int(stats.get("total_chunks") or 0),
            fast_page=paged and stats["total_chunks"] > MAX_JSON_CHUNKS,
        )

        # 若向量模型已载入内存（或显式请求且本地已缓存），执行 RRF 混合检索；绝不因下载模型阻塞本地直搜
        vec_results: List[Dict[str, Any]] = []
        if use_vector != "off" and self.vectors is not None and len(self.vectors) > 0:
            if self.embed_model is None and use_vector == "force" and is_local_embed_model_cached():
                try:
                    self.embed_model = load_embed_model(allow_download=False)
                except Exception:
                    self.embed_model = None
            if self.embed_model is not None:
                try:
                    vec_results = self._vector_search(
                        q, norm_scopes, top_k=fetch_limit, include_dev_formats=effective_include_dev
                    )
                except Exception:
                    vec_results = []

        if vec_results:
            mode = "hybrid_rrf"
            rrf_k = 60.0
            fused: Dict[Tuple[str, int], Dict[str, Any]] = {}
            rrf_scores: Dict[Tuple[str, int], float] = {}

            for rank, item in enumerate(kw_results, 1):
                key = (item.get("source", ""), int(item.get("chunk_index", 0)))
                fused[key] = item
                q_mult = _compute_quality_multiplier(item.get("file_name", ""), item.get("content", ""), item.get("source", ""))
                rrf_scores[key] = rrf_scores.get(key, 0.0) + (1.0 / (rrf_k + rank)) * q_mult

            for rank, item in enumerate(vec_results, 1):
                key = (item.get("source", ""), int(item.get("chunk_index", 0)))
                if key not in fused:
                    fused[key] = item
                q_mult = _compute_quality_multiplier(item.get("file_name", ""), item.get("content", ""), item.get("source", ""))
                rrf_scores[key] = rrf_scores.get(key, 0.0) + (1.0 / (rrf_k + rank)) * q_mult

            ranked_keys = sorted(rrf_scores.keys(), key=lambda k: rrf_scores[k], reverse=True)[:fetch_limit]
            raw_final_list = []
            max_rrf = rrf_scores[ranked_keys[0]] if ranked_keys else 1.0
            for k in ranked_keys:
                item = dict(fused[k])
                item["score"] = round(min(0.99, 0.45 + (rrf_scores[k] / max(max_rrf, 1e-6)) * 0.54), 4)
                item["match_mode"] = "hybrid_rrf"
                raw_final_list.append(item)
        else:
            mode = "local_keyword"
            raw_final_list = []
            for item in kw_results[:fetch_limit]:
                copied = dict(item)
                copied["match_mode"] = "local_keyword"
                raw_final_list.append(copied)

        raw_hit_count = len(raw_final_list)

        if dedupe_by_file:
            grouped_order: List[str] = []
            grouped_items: Dict[str, List[Dict[str, Any]]] = {}
            for item in raw_final_list:
                src = item.get("source", "")
                fkey = os.path.normcase(os.path.abspath(src)) if src else str(item.get("file_name", "")).lower()
                if fkey not in grouped_items:
                    grouped_order.append(fkey)
                    grouped_items[fkey] = [item]
                else:
                    grouped_items[fkey].append(item)

            formatted: List[Dict[str, Any]] = []
            for idx, fkey in enumerate(grouped_order[:top_k], 1):
                group = grouped_items[fkey]
                primary = group[0]
                content = primary.get("content", "")
                matched = primary.get("matched_terms") or [t for t in terms if t.lower() in content.lower()]
                extra_hits: List[Dict[str, Any]] = []
                for sub in group[1:9]:
                    sub_content = sub.get("content", "")
                    sub_matched = sub.get("matched_terms") or [t for t in terms if t.lower() in sub_content.lower()]
                    extra_hits.append(
                        {
                            "chunk_id": sub.get("chunk_id", 0),
                            "location": sub.get("location", "正文"),
                            "chunk_index": int(sub.get("chunk_index", 0)),
                            "score": round(float(sub.get("score", 0.0)), 4),
                            "matched_terms": sub_matched,
                            "snippet": _make_snippet(sub_content, sub_matched or terms, max_len=200),
                            "content": sub_content,
                        }
                    )
                fn = primary.get("file_name", "未知文档")
                src = primary.get("source", "")
                formatted.append(
                    {
                        "rank": idx,
                        "chunk_id": primary.get("chunk_id", idx),
                        "file_name": fn,
                        "ext": _get_file_ext(fn, src).lstrip(".") or "txt",
                        "category": primary.get("category", "知识库"),
                        "source": src,
                        "location": primary.get("location", "正文"),
                        "chunk_index": int(primary.get("chunk_index", 0)),
                        "score": round(float(primary.get("score", 0.0)), 4),
                        "matched_terms": matched,
                        "snippet": _make_snippet(content, matched or terms),
                        "content": content,
                        "match_mode": primary.get("match_mode", mode),
                        "hit_count": len(group),
                        "extra_hits": extra_hits,
                    }
                )
        else:
            formatted = []
            for idx, item in enumerate(raw_final_list[:top_k], 1):
                content = item.get("content", "")
                matched = item.get("matched_terms") or [t for t in terms if t.lower() in content.lower()]
                fn = item.get("file_name", "未知文档")
                src = item.get("source", "")
                formatted.append(
                    {
                        "rank": idx,
                        "chunk_id": item.get("chunk_id", idx),
                        "file_name": fn,
                        "ext": _get_file_ext(fn, src).lstrip(".") or "txt",
                        "category": item.get("category", "知识库"),
                        "source": src,
                        "location": item.get("location", "正文"),
                        "chunk_index": int(item.get("chunk_index", 0)),
                        "score": round(float(item.get("score", 0.0)), 4),
                        "matched_terms": matched,
                        "snippet": _make_snippet(content, matched or terms),
                        "content": content,
                        "match_mode": item.get("match_mode", mode),
                        "hit_count": 1,
                        "extra_hits": [],
                    }
                )

        search_ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "query": q,
            "results": formatted,
            "search_ms": search_ms,
            "mode": mode,
            "fts_strategy": fts_strategy,
            "core_terms": clean_segs,
            "dedupe_by_file": bool(dedupe_by_file),
            "include_dev_formats": effective_include_dev,
            "raw_hit_count": raw_hit_count,
            "total_indexed_files": stats["total_files"],
            "total_indexed_chunks": stats["total_chunks"],
        }

    def search(self, query: str, top_k: int = 8, scope_paths: Optional[List[str]] = None):
        """兼容旧调用签名：返回 (results, search_ms)。"""
        out = self.search_local(query=query, top_k=top_k, scope_paths=scope_paths)
        return out["results"], out["search_ms"]

    def ask_stream(
        self,
        query: str,
        top_k: Optional[int] = None,
        scope_paths: Optional[List[str]] = None,
        selected_chunks: Optional[List[Dict[str, Any]]] = None,
        pipeline_mode: str = "single",
        local_profile_id: Optional[str] = None,
        cloud_profile_id: Optional[str] = None,
        depth_mode: str = "deep",
        history: Optional[List[Dict[str, Any]]] = None,
        client=None,
    ) -> Generator[str, None, None]:
        """流式 AI 整理：支持全选多篇智能分配上下文、深度扩散/严格原文切换、多轮追问上下文及两段协作路由。"""
        import notes_store

        self.config = load_config()
        settings = model_adapter.load_model_settings(self.config)
        boundary = model_adapter.compute_data_boundary(settings)
        policy = model_adapter.resolve_context_policy(settings)
        eff_depth_mode = model_adapter.normalize_depth_mode(depth_mode)
        effective_top_k = top_k if top_k is not None else policy["top_k"]
        max_ctx_chars = policy["max_context_chars"]
        p_mode = "local_then_cloud" if str(pipeline_mode or "").lower() == "local_then_cloud" else "single"

        history_budget = 2400 if policy["compact_prompt"] else 8000
        clean_history = _normalize_chat_history(history, max_turns=8, max_total_chars=history_budget)

        if selected_chunks:
            # 用户手动/全选的文档不再死卡 5 条，最多支持 30 条并按总上下文预算公平分配每篇核心片段
            results = []
            for idx, item in enumerate(selected_chunks[:30], 1):
                results.append(
                    {
                        "rank": idx,
                        "file_name": item.get("file_name", "选中片段"),
                        "category": item.get("category", "用户勾选"),
                        "source": item.get("source", ""),
                        "location": item.get("location", "正文"),
                        "score": float(item.get("score", 1.0)),
                        "snippet": item.get("snippet") or _make_snippet(item.get("content", ""), []),
                        "content": item.get("content", ""),
                    }
                )
            search_ms = 0.0
            search_mode = "selected_chunks"
            target_results = results
            # 按勾选篇数动态保障每篇都能进入上下文，绝不因默认 compact/standard 预算而丢弃后半批文档
            min_budget_for_selected = len(target_results) * (260 if policy["compact_prompt"] else 620)
            if not policy["compact_prompt"] and len(target_results) > 8:
                max_ctx_chars = max(max_ctx_chars, 12000, min_budget_for_selected)
            else:
                max_ctx_chars = max(max_ctx_chars, min_budget_for_selected)
        else:
            search_out = self.search_local(query=query, top_k=effective_top_k, scope_paths=scope_paths)
            results = search_out["results"]
            search_ms = search_out["search_ms"]
            search_mode = search_out["mode"]
            target_results = results[:effective_top_k]

        citations = [
            {
                "index": i,
                "category": r.get("category", "知识库"),
                "file_name": r.get("file_name", "未知文档"),
                "location": r.get("location", "正文"),
                "score": r.get("score", 0.0),
                "source": r.get("source", ""),
                "snippet": r.get("snippet", ""),
                "content": r.get("content", ""),
            }
            for i, r in enumerate(target_results, 1)
        ]

        yield (
            json.dumps(
                {
                    "type": "meta",
                    "search_ms": search_ms,
                    "search_mode": search_mode,
                    "citations": citations,
                    "boundary": boundary,
                    "model_name": settings.get("model_name", ""),
                    "reasoning_effort": settings.get("reasoning_effort", "auto"),
                    "context_policy": policy,
                    "pipeline_mode": p_mode,
                    "depth_mode": eff_depth_mode,
                    "history_messages": len(clean_history),
                },
                ensure_ascii=False,
            )
            + "\n"
        )

        if not target_results and not clean_history:
            yield (
                json.dumps(
                    {
                        "type": "token",
                        "content": "本地知识库中暂未匹配到相关内容。请先在左侧关联本地文件夹或上传文档并点击「扫描入库」，或放宽左侧目录勾选范围后重试。",
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            yield json.dumps({"type": "done"}, ensure_ascii=False) + "\n"
            return

        ctx = (
            model_adapter.build_context_text(target_results, max_context_chars=max_ctx_chars)
            if target_results
            else ""
        )

        if p_mode == "local_then_cloud":
            yield from self._run_local_then_cloud_pipeline(
                query=query,
                ctx=ctx,
                base_settings=settings,
                local_profile_id=local_profile_id,
                cloud_profile_id=cloud_profile_id,
                depth_mode=eff_depth_mode,
                clean_history=clean_history,
                client=client,
                notes_store_mod=notes_store,
            )
            return

        system_prompt = model_adapter.get_effective_system_prompt(
            settings,
            compact=policy["compact_prompt"],
            depth_mode=eff_depth_mode,
        )
        if ctx:
            if eff_depth_mode == "strict":
                instruction = "请严格仅依据以上本地参考资料整理回答，零外部延伸，并在对应结论后使用 [1]、[2] 标注来源。"
            else:
                instruction = (
                    "请以以上本地参考资料为核心事实依据（关键结论后标注 [1]、[2]），"
                    "并结合专业方法论深度展开可落地框架、量化指标、分阶段 SOP 与风控避坑清单，"
                    "用「💡 AI 延伸补充」清晰区分延伸分析部分。"
                )
            user_prompt = f"用户问题：{query}\n\n【本地匹配参考资料（共 {len(target_results)} 篇）】：\n{ctx}\n\n{instruction}"
        else:
            user_prompt = f"用户追问：{query}\n\n请基于上文已有讨论与结论直接继续迭代优化回答。"

        messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if clean_history:
            messages.extend(clean_history)
        messages.append({"role": "user", "content": user_prompt})

        for ev in model_adapter.stream_chat(settings, messages, temperature=0.3, client=client):
            yield json.dumps(ev, ensure_ascii=False) + "\n"

    def _run_local_then_cloud_pipeline(
        self,
        query: str,
        ctx: str,
        base_settings: Dict[str, Any],
        local_profile_id: Optional[str],
        cloud_profile_id: Optional[str],
        depth_mode: str = "deep",
        clean_history: Optional[List[Dict[str, str]]] = None,
        client=None,
        notes_store_mod=None,
    ) -> Generator[str, None, None]:
        """两段式协作路由：阶段 1 本地轻量提炼/脱敏 -> 阶段 2 强模型深度成稿；全程严格遵守 strict_offline。"""
        strict_offline = bool(base_settings.get("strict_offline", False))
        profiles = notes_store_mod.list_model_profiles(include_secret=True, strict_offline=strict_offline)

        local_prof = None
        cloud_prof = None
        if local_profile_id:
            local_prof = next((p for p in profiles if p["id"] == local_profile_id), None)
        if not local_prof:
            local_prof = next((p for p in profiles if p["mode"] == "local"), None)

        if cloud_profile_id:
            cloud_prof = next((p for p in profiles if p["id"] == cloud_profile_id), None)
        if not cloud_prof:
            cloud_prof = next((p for p in profiles if p["mode"] != "local"), None)

        if not local_prof:
            yield json.dumps({"type": "error", "message": "未找到可用的本地模型档位，请先在「模型与档位」中新增本机 Ollama / LM Studio 档位。"}, ensure_ascii=False) + "\n"
            return
        if not cloud_prof:
            yield json.dumps({"type": "error", "message": "未找到可用的第二阶段强模型档位，请先在「模型与档位」中配置云端或强模型档位。"}, ensure_ascii=False) + "\n"
            return

        # 在发起任何外发前，强制校验两段目标的 strict_offline 合规护栏
        stage1_settings = {**base_settings, **local_prof, "strict_offline": strict_offline}
        stage2_settings = {**base_settings, **cloud_prof, "strict_offline": strict_offline}
        try:
            model_adapter.validate_for_request(stage1_settings)
            model_adapter.validate_for_request(stage2_settings)
        except (model_adapter.StrictOfflineBlockedError, model_adapter.ModelConfigError) as e:
            yield json.dumps({"type": "error", "stage": "guard", "message": str(e)}, ensure_ascii=False) + "\n"
            return

        # 阶段 1：本地轻量模型要点提炼
        yield json.dumps(
            {
                "type": "stage",
                "stage": "local_extract",
                "label": f"阶段 1/2 · 本地模型提炼要点 ({stage1_settings['model_name']})",
                "model_name": stage1_settings["model_name"],
            },
            ensure_ascii=False,
        ) + "\n"

        compact_ctx = ctx[:2400]
        s1_messages = [
            {
                "role": "system",
                "content": "你是本机要点提炼助手。请从参考资料中提取与问题相关的关键事实、指标与引用编号 [1][2]，输出简洁要点摘要并隐去无关敏感细节。",
            },
            {"role": "user", "content": f"问题：{query}\n\n本地原文片段：\n{compact_ctx}"},
        ]

        distilled_parts: List[str] = []
        for ev in model_adapter.stream_chat(stage1_settings, s1_messages, temperature=0.2, client=client):
            et = ev.get("type")
            if et == "error":
                yield json.dumps({"type": "error", "stage": "local_extract", "message": f"本地提炼阶段失败：{ev.get('message')}"}, ensure_ascii=False) + "\n"
                return
            if et == "token":
                txt = ev.get("content") or ""
                distilled_parts.append(txt)
                yield json.dumps({"type": "thinking", "content": txt}, ensure_ascii=False) + "\n"

        distilled = "".join(distilled_parts).strip() or compact_ctx

        # 阶段 2：强模型深度成稿
        yield json.dumps(
            {
                "type": "stage",
                "stage": "cloud_synthesis",
                "label": f"阶段 2/2 · 强模型深度成稿 ({stage2_settings['model_name']})",
                "model_name": stage2_settings["model_name"],
            },
            ensure_ascii=False,
        ) + "\n"

        s2_system = model_adapter.get_effective_system_prompt(
            stage2_settings,
            compact=False,
            depth_mode=depth_mode,
        )
        s2_messages: List[Dict[str, str]] = [{"role": "system", "content": s2_system}]
        if clean_history:
            s2_messages.extend(clean_history)
        s2_messages.append(
            {
                "role": "user",
                "content": (
                    f"用户问题：{query}\n\n"
                    f"【由本机模型预先提炼的脱敏要点摘要】：\n{distilled}\n\n"
                    "请基于以上要点深度整合，输出结构清晰的最终方案，并保留原始引用编号 [1][2]。"
                ),
            }
        )
        for ev in model_adapter.stream_chat(stage2_settings, s2_messages, temperature=0.3, client=client):
            yield json.dumps(ev, ensure_ascii=False) + "\n"
