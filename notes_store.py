"""星空本地知识大脑 · 便签条与查找历史本地 SQLite 持久化存储 (workspace.db)。

特性：
- 数据存放于 STARSKY_DATA_DIR/brain_data/workspace.db（WAL 模式），重启或更换浏览器绝不丢失。
- 自动兼容迁移旧版 notes.json 数据（仅当 sticky_notes 为空且旧文件存在时迁移一次）。
- 完整支持便签分类归档、标签、关键词检索、置顶、来源溯源，以及查找历史收藏与归类回溯。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app_paths import get_notes_file, get_workspace_db_file

_DB_INIT_LOCK = threading.Lock()

VALID_COLORS = {"amber", "sky", "sage", "slate"}
LEGACY_COLOR_MAP = {
    "blue": "sky",
    "stone": "slate",
    "amber": "amber",
    "sky": "sky",
    "sage": "sage",
    "slate": "slate",
}


def normalize_color(raw: Any) -> str:
    val = str(raw or "amber").strip().lower()
    return LEGACY_COLOR_MAP.get(val, "amber")


def _normalize_tags(raw: Any) -> List[str]:
    if isinstance(raw, str):
        items = [t.strip() for t in raw.replace("，", ",").split(",") if t.strip()]
    elif isinstance(raw, list):
        items = [str(t).strip() for t in raw if str(t).strip()]
    else:
        items = []
    out: List[str] = []
    seen = set()
    for t in items:
        clean = t[:24]
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
        if len(out) >= 10:
            break
    return out


def _normalize_source_ref(payload: Dict[str, Any]) -> Dict[str, str]:
    raw_ref = payload.get("source_ref")
    ref: Dict[str, str] = {}
    if isinstance(raw_ref, dict):
        ref = {
            "file_name": str(raw_ref.get("file_name") or "").strip(),
            "source": str(raw_ref.get("source") or "").strip(),
            "location": str(raw_ref.get("location") or "").strip(),
        }
    elif isinstance(raw_ref, str) and raw_ref.strip():
        try:
            parsed = json.loads(raw_ref)
            if isinstance(parsed, dict):
                ref = {
                    "file_name": str(parsed.get("file_name") or "").strip(),
                    "source": str(parsed.get("source") or "").strip(),
                    "location": str(parsed.get("location") or "").strip(),
                }
            else:
                ref = {"source": raw_ref.strip(), "file_name": "", "location": ""}
        except Exception:
            ref = {"source": raw_ref.strip(), "file_name": "", "location": ""}

    # 兼容顶层字段传入 (file_name / source / location)
    for k in ("file_name", "source", "location"):
        if payload.get(k):
            ref[k] = str(payload.get(k) or "").strip()
        else:
            ref.setdefault(k, "")
    return ref


def _row_to_note(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        tags = json.loads(row["tags"] or "[]")
        if not isinstance(tags, list):
            tags = []
    except Exception:
        tags = []

    try:
        source_ref = json.loads(row["source_ref"] or "{}")
        if not isinstance(source_ref, dict):
            source_ref = {"source": str(source_ref), "file_name": "", "location": ""}
    except Exception:
        source_ref = {"source": str(row["source_ref"] or ""), "file_name": "", "location": ""}

    return {
        "id": row["id"],
        "title": row["title"],
        "content": row["content"],
        "category": row["category"] or "默认",
        "tags": tags,
        "color": normalize_color(row["color"]),
        "pinned": bool(row["pinned"]),
        "source_ref": source_ref,
        "file_name": source_ref.get("file_name", ""),
        "source": source_ref.get("source", ""),
        "location": source_ref.get("location", ""),
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }


def _row_to_history(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "query": row["query"],
        "mode": row["mode"] or "search",
        "scope_summary": row["scope_summary"] or "",
        "task_id": row["task_id"], "status": row["status"],
        "hit_count": int(row["hit_count"] or 0),
        "search_ms": round(float(row["search_ms"] or 0.0), 2),
        "category": row["category"] or "默认",
        "starred": bool(row["starred"]),
        "created_at": float(row["created_at"]),
    }


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = db_path if db_path is not None else get_workspace_db_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    with _DB_INIT_LOCK:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS topic_overrides (
                source TEXT PRIMARY KEY,
                topic TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sticky_notes (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '默认',
                tags TEXT NOT NULL DEFAULT '[]',
                color TEXT NOT NULL DEFAULT 'amber',
                pinned INTEGER NOT NULL DEFAULT 0,
                source_ref TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_notes_category ON sticky_notes(category);
            CREATE INDEX IF NOT EXISTS idx_notes_pinned_updated ON sticky_notes(pinned DESC, updated_at DESC);

            CREATE TABLE IF NOT EXISTS task_tabs (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, chat_id TEXT NOT NULL,
                updated REAL NOT NULL, snapshot TEXT NOT NULL, version INTEGER NOT NULL,
                closed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS search_history (
                id TEXT PRIMARY KEY,
                query TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'search',
                scope_summary TEXT NOT NULL DEFAULT '',
                hit_count INTEGER NOT NULL DEFAULT 0,
                search_ms REAL NOT NULL DEFAULT 0,
                category TEXT NOT NULL DEFAULT '默认',
                starred INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_history_created ON search_history(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_history_starred ON search_history(starred DESC, created_at DESC);

            CREATE TABLE IF NOT EXISTS model_profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'local',
                provider TEXT NOT NULL DEFAULT 'ollama',
                api_base TEXT NOT NULL,
                api_key TEXT NOT NULL DEFAULT '',
                model_name TEXT NOT NULL,
                context_profile TEXT NOT NULL DEFAULT 'auto',
                reasoning_effort TEXT NOT NULL DEFAULT 'auto',
                enabled_models TEXT NOT NULL DEFAULT '[]',
                last_check_status TEXT NOT NULL DEFAULT '',
                last_check_ms REAL NOT NULL DEFAULT 0,
                last_check_at REAL NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_profiles_active ON model_profiles(is_active DESC, updated_at DESC);
            """
        )
        conn.commit()
        columns = {r[1] for r in conn.execute("PRAGMA table_info(search_history)")}
        for column in ("task_id", "settings", "status"):
            if column not in columns:
                conn.execute(f"ALTER TABLE search_history ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        _ensure_model_profiles_schema(conn)
        _maybe_migrate_legacy_notes_json(conn)
    return conn


def _ensure_model_profiles_schema(conn: sqlite3.Connection) -> None:
    """对老版本 SQLite 数据库安全幂等补齐 model_profiles 新列，绝不丢失已有数据。"""
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(model_profiles)").fetchall()}
    migrations = [
        ("reasoning_effort", "TEXT NOT NULL DEFAULT 'auto'"),
        ("enabled_models", "TEXT NOT NULL DEFAULT '[]'"),
        ("last_check_status", "TEXT NOT NULL DEFAULT ''"),
        ("last_check_ms", "REAL NOT NULL DEFAULT 0"),
        ("last_check_at", "REAL NOT NULL DEFAULT 0"),
    ]
    changed = False
    for col_name, col_def in migrations:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE model_profiles ADD COLUMN {col_name} {col_def}")
            changed = True
    if changed:
        conn.commit()


def _maybe_migrate_legacy_notes_json(conn: sqlite3.Connection) -> None:
    """若存在旧版 notes.json 且 SQLite 中尚无便签，自动一次性迁移，避免升级丢数据。"""
    legacy_file = get_notes_file()
    if not legacy_file.exists():
        return
    cnt = int(conn.execute("SELECT COUNT(*) FROM sticky_notes").fetchone()[0])
    if cnt > 0:
        return
    try:
        raw = json.loads(legacy_file.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not raw:
            return
        now = time.time()
        with conn:
            for item in raw:
                if not isinstance(item, dict):
                    continue
                nid = str(item.get("id") or uuid.uuid4().hex[:12])
                content = str(item.get("content") or "").strip()
                title = str(item.get("title") or "").strip() or content[:28].replace("\n", " ") or "未命名便签"
                cat = str(item.get("category") or "默认").strip()[:32] or "默认"
                tags = _normalize_tags(item.get("tags"))
                color = normalize_color(item.get("color"))
                pinned = 1 if item.get("pinned") else 0
                src_ref = _normalize_source_ref(item)
                c_at = float(item.get("created_at") or now)
                u_at = float(item.get("updated_at") or c_at)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO sticky_notes
                        (id, title, content, category, tags, color, pinned, source_ref, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        nid,
                        title[:120],
                        content,
                        cat,
                        json.dumps(tags, ensure_ascii=False),
                        color,
                        pinned,
                        json.dumps(src_ref, ensure_ascii=False),
                        c_at,
                        u_at,
                    ),
                )
    except Exception:
        pass


# ==============================================================================
# 便签条 CRUD 与分类统计
# ==============================================================================


def list_notes(
    category: str = "",
    tag: str = "",
    q: str = "",
    pinned: Optional[bool] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    conn = _connect(db_path)
    try:
        clauses: List[str] = []
        params: List[Any] = []
        if category.strip():
            clauses.append("category = ?")
            params.append(category.strip())
        if pinned is not None:
            clauses.append("pinned = ?")
            params.append(1 if pinned else 0)
        if q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(title LIKE ? OR content LIKE ? OR category LIKE ? OR tags LIKE ?)")
            params.extend([like, like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM sticky_notes {where} ORDER BY pinned DESC, updated_at DESC"
        rows = conn.execute(sql, params).fetchall()
        notes = [_row_to_note(r) for r in rows]
        if tag.strip():
            t_target = tag.strip()
            notes = [n for n in notes if t_target in n["tags"]]
        return notes
    finally:
        conn.close()


def create_note(payload: Dict[str, Any], db_path: Optional[Path] = None) -> Dict[str, Any]:
    content = str(payload.get("content") or "").strip()
    title = str(payload.get("title") or "").strip()
    if not content and not title:
        raise ValueError("便签标题和内容不能同时为空")

    category = str(payload.get("category") or "默认").strip()[:32] or "默认"
    tags = _normalize_tags(payload.get("tags"))
    color = normalize_color(payload.get("color"))
    pinned = 1 if payload.get("pinned") else 0
    source_ref = _normalize_source_ref(payload)
    now = time.time()
    note_id = str(payload.get("id") or uuid.uuid4().hex[:12])[:32]
    final_title = (title[:120] or content[:28].replace("\n", " "))

    conn = _connect(db_path)
    try:
        with conn:
            inserted = conn.execute(
                """
                INSERT INTO sticky_notes
                    (id, title, content, category, tags, color, pinned, source_ref, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
                """,
                (
                    note_id,
                    final_title,
                    content,
                    category,
                    json.dumps(tags, ensure_ascii=False),
                    color,
                    pinned,
                    json.dumps(source_ref, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        row = conn.execute("SELECT * FROM sticky_notes WHERE id = ?", (note_id,)).fetchone()
        # A lost HTTP acknowledgement can cause a manual retry with the same ID.
        if not inserted.rowcount and (
            row["title"], row["content"], row["category"], json.loads(row["tags"]),
            row["color"], row["pinned"], json.loads(row["source_ref"])
        ) != (final_title, content, category, tags, color, pinned, source_ref):
            raise sqlite3.IntegrityError("note id already exists")
        return _row_to_note(row)
    finally:
        conn.close()


def update_note(note_id: str, payload: Dict[str, Any], db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM sticky_notes WHERE id = ?", (note_id,)).fetchone()
        if not row:
            return None
        cur = _row_to_note(row)

        title = str(payload["title"]).strip()[:120] if "title" in payload else cur["title"]
        content = str(payload["content"]).strip() if "content" in payload else cur["content"]
        category = (str(payload["category"]).strip()[:32] or "默认") if "category" in payload else cur["category"]
        tags = _normalize_tags(payload["tags"]) if "tags" in payload else cur["tags"]
        color = normalize_color(payload["color"]) if "color" in payload else cur["color"]
        pinned = (1 if payload["pinned"] else 0) if "pinned" in payload else (1 if cur["pinned"] else 0)
        if any(k in payload for k in ("source_ref", "file_name", "source", "location")):
            merged_ref = dict(cur["source_ref"])
            merged_ref.update({k: v for k, v in _normalize_source_ref(payload).items() if v})
        else:
            merged_ref = cur["source_ref"]
        now = time.time()

        with conn:
            conn.execute(
                """
                UPDATE sticky_notes
                SET title = ?, content = ?, category = ?, tags = ?, color = ?, pinned = ?, source_ref = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    title or cur["title"],
                    content,
                    category,
                    json.dumps(tags, ensure_ascii=False),
                    color,
                    pinned,
                    json.dumps(merged_ref, ensure_ascii=False),
                    now,
                    note_id,
                ),
            )
        updated_row = conn.execute("SELECT * FROM sticky_notes WHERE id = ?", (note_id,)).fetchone()
        return _row_to_note(updated_row)
    finally:
        conn.close()


def delete_note(note_id: str, db_path: Optional[Path] = None) -> bool:
    conn = _connect(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM sticky_notes WHERE id = ?", (note_id,))
            return cur.rowcount > 0
    finally:
        conn.close()


def get_note_categories(db_path: Optional[Path] = None) -> Dict[str, Any]:
    conn = _connect(db_path)
    try:
        cat_rows = conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM sticky_notes GROUP BY category ORDER BY cnt DESC, category ASC"
        ).fetchall()
        categories = [{"name": r["category"] or "默认", "count": int(r["cnt"])} for r in cat_rows]

        tag_counts: Dict[str, int] = {}
        all_rows = conn.execute("SELECT tags FROM sticky_notes").fetchall()
        for r in all_rows:
            try:
                tlist = json.loads(r["tags"] or "[]")
                if isinstance(tlist, list):
                    for t in tlist:
                        ts = str(t).strip()
                        if ts:
                            tag_counts[ts] = tag_counts.get(ts, 0) + 1
            except Exception:
                pass
        tags = [{"name": k, "count": v} for k, v in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        total = int(conn.execute("SELECT COUNT(*) FROM sticky_notes").fetchone()[0])
        return {"categories": categories, "tags": tags, "total": total}
    finally:
        conn.close()


# ==============================================================================
# 查找历史持久化与收藏归类
# ==============================================================================


def record_search_history(
    query: str,
    mode: str = "search",
    scope_summary: str = "",
    hit_count: int = 0,
    search_ms: float = 0.0,
    category: str = "默认",
    db_path: Optional[Path] = None,
    task_id: str = "",
    settings: Optional[dict] = None,
) -> Optional[Dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return None
    m = "ai" if str(mode).lower() == "ai" else "search"
    cat = (category or "默认").strip()[:32] or "默认"
    now = time.time()
    hid = uuid.uuid4().hex[:12]

    conn = _connect(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO search_history
                    (id, query, mode, scope_summary, hit_count, search_ms, category, starred, created_at, task_id, settings, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (hid, q, m, (scope_summary or "")[:120], int(hit_count), round(float(search_ms), 2), cat, now,
                 task_id, json.dumps(settings or {}, ensure_ascii=False), "pending" if settings else ""),
            )
        row = conn.execute("SELECT * FROM search_history WHERE id = ?", (hid,)).fetchone()
        return _row_to_history(row) if row else None
    finally:
        conn.close()


def list_search_history(
    starred: Optional[bool] = None,
    category: str = "",
    q: str = "",
    limit: int = 80,
    db_path: Optional[Path] = None,
    mode: str = "", day: str = "", offset: int = 0,
) -> Dict[str, Any]:
    conn = _connect(db_path)
    try:
        clauses: List[str] = []
        params: List[Any] = []
        if mode in ("search", "ai"):
            clauses.append("mode=?")
            params.append(mode)
        if day:
            clauses.append("date(created_at,'unixepoch','localtime')=?")
            params.append(day)
        if starred is not None:
            clauses.append("starred = ?")
            params.append(1 if starred else 0)
        if category.strip():
            clauses.append("category = ?")
            params.append(category.strip())
        if q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(query LIKE ? OR category LIKE ? OR scope_summary LIKE ?)")
            params.extend([like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(int(limit or 80), 200))
        rows = conn.execute(
            f"SELECT id,query,mode,scope_summary,hit_count,search_ms,category,starred,created_at,task_id,status "
            f"FROM search_history {where} ORDER BY starred DESC, created_at DESC,id DESC LIMIT ? OFFSET ?",
            [*params, lim + 1, max(0,offset)],
        ).fetchall()
        items = [_row_to_history(r) for r in rows[:lim]]

        cat_rows = conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM search_history WHERE (? = '' OR mode=?) "
            "GROUP BY category ORDER BY cnt DESC, category ASC", (mode, mode)
        ).fetchall()
        categories = [{"name": r["category"] or "默认", "count": int(r["cnt"])} for r in cat_rows]
        return {"history": items, "categories": categories, "total": len(items), "more": len(rows) > lim}
    finally:
        conn.close()


def star_search_history(
    hist_id: str,
    starred: Optional[bool] = None,
    category: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM search_history WHERE id = ?", (hist_id,)).fetchone()
        if not row:
            return None
        new_starred = (1 if starred else 0) if starred is not None else (0 if row["starred"] else 1)
        new_cat = (str(category).strip()[:32] or "默认") if category is not None else (row["category"] or "默认")
        with conn:
            conn.execute(
                "UPDATE search_history SET starred = ?, category = ? WHERE id = ?",
                (new_starred, new_cat, hist_id),
            )
        updated = conn.execute("SELECT * FROM search_history WHERE id = ?", (hist_id,)).fetchone()
        return _row_to_history(updated)
    finally:
        conn.close()


def delete_search_history_item(hist_id: str, db_path: Optional[Path] = None) -> bool:
    conn = _connect(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM search_history WHERE id = ?", (hist_id,))
            return cur.rowcount > 0
    finally:
        conn.close()


def clear_search_history(keep_starred: bool = False, db_path: Optional[Path] = None, mode: str = "") -> int:
    conn = _connect(db_path)
    try:
        with conn:
            where = "starred=0" if keep_starred else "1"
            if mode in ("search", "ai"):
                cur = conn.execute(f"DELETE FROM search_history WHERE {where} AND mode=?", (mode,))
            else:
                cur = conn.execute(f"DELETE FROM search_history WHERE {where}")
            return cur.rowcount
    finally:
        conn.close()


# ==============================================================================
# 多档位模型池 (model_profiles) — 严格脱敏，支持快速切换与协作路由
# ==============================================================================


def _normalize_enabled_models(raw: Any) -> List[str]:
    if raw is None:
        return []
    items: Any = raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            items = json.loads(s)
        except Exception:
            items = [part.strip() for part in s.split(",") if part.strip()]
    if not isinstance(items, list):
        return []
    out: List[str] = []
    seen = set()
    for it in items:
        m = str(it or "").strip()
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    return out


def _normalize_check_status(val: Any) -> str:
    s = str(val or "").strip().lower()
    return s if s in {"connected", "partial", "failed"} else ""


def _row_to_profile(row: sqlite3.Row, include_secret: bool = False, strict_offline: bool = False) -> Dict[str, Any]:
    import model_adapter

    raw_key = row["api_key"] or ""
    row_keys = set(row.keys())
    effort = model_adapter.normalize_reasoning_effort(
        row["reasoning_effort"] if "reasoning_effort" in row_keys else "auto"
    )
    enabled_models = _normalize_enabled_models(row["enabled_models"] if "enabled_models" in row_keys else "[]")
    last_check_status = _normalize_check_status(row["last_check_status"] if "last_check_status" in row_keys else "")
    last_check_ms = float(row["last_check_ms"] or 0.0) if "last_check_ms" in row_keys else 0.0
    last_check_at = float(row["last_check_at"] or 0.0) if "last_check_at" in row_keys else 0.0

    settings_preview = {
        "mode": row["mode"],
        "provider": row["provider"],
        "api_base": row["api_base"],
        "model_name": row["model_name"],
        "context_profile": row["context_profile"] or "auto",
        "reasoning_effort": effort,
        "strict_offline": strict_offline,
    }
    item: Dict[str, Any] = {
        "id": row["id"],
        "name": row["name"],
        "mode": row["mode"],
        "provider": row["provider"],
        "api_base": row["api_base"],
        "api_key_masked": model_adapter.mask_api_key(raw_key),
        "has_api_key": not model_adapter.is_placeholder_key(raw_key),
        "model_name": row["model_name"],
        "context_profile": row["context_profile"] or "auto",
        "reasoning_effort": effort,
        "enabled_models": enabled_models,
        "last_check_status": last_check_status,
        "last_check_ms": last_check_ms,
        "last_check_at": last_check_at,
        "context_policy": model_adapter.resolve_context_policy(settings_preview),
        "boundary": model_adapter.compute_data_boundary(settings_preview),
        "is_active": bool(row["is_active"]),
        "updated_at": float(row["updated_at"]),
    }
    if include_secret:
        item["api_key"] = raw_key
    return item


def ensure_default_profile_from_config(cfg=None, db_path: Optional[Path] = None) -> None:
    """若 model_profiles 表为空，从当前 config.ini 种子化首个活跃档位，确保无缝升级。"""
    import model_adapter

    conn = _connect(db_path)
    try:
        cnt = int(conn.execute("SELECT COUNT(*) FROM model_profiles").fetchone()[0])
        if cnt > 0:
            return
        s = model_adapter.load_model_settings(cfg)
        preset = model_adapter.PRESET_MAP.get(s["provider"], {})
        default_name = f"{preset.get('name', s['provider'])} · {s['model_name']}"[:60]
        pid = uuid.uuid4().hex[:12]
        seed_enabled = [s["model_name"]] if s.get("model_name") else []
        with conn:
            conn.execute(
                """
                INSERT INTO model_profiles
                    (id, name, mode, provider, api_base, api_key, model_name, context_profile, reasoning_effort,
                     enabled_models, last_check_status, last_check_ms, last_check_at, is_active, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', 0, 0, 1, ?)
                """,
                (
                    pid,
                    default_name,
                    s["mode"],
                    s["provider"],
                    s["api_base"],
                    s["api_key"],
                    s["model_name"],
                    s.get("context_profile", "auto"),
                    model_adapter.normalize_reasoning_effort(s.get("reasoning_effort", "auto")),
                    json.dumps(seed_enabled, ensure_ascii=False),
                    time.time(),
                ),
            )
    finally:
        conn.close()


def list_model_profiles(
    include_secret: bool = False,
    strict_offline: bool = False,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    ensure_default_profile_from_config(db_path=db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM model_profiles ORDER BY is_active DESC, updated_at DESC").fetchall()
        return [_row_to_profile(r, include_secret=include_secret, strict_offline=strict_offline) for r in rows]
    finally:
        conn.close()


def get_model_profile(
    profile_id: str,
    include_secret: bool = False,
    strict_offline: bool = False,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (profile_id,)).fetchone()
        return _row_to_profile(row, include_secret=include_secret, strict_offline=strict_offline) if row else None
    finally:
        conn.close()


def get_active_model_profile(
    include_secret: bool = False,
    strict_offline: bool = False,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    ensure_default_profile_from_config(db_path=db_path)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM model_profiles ORDER BY is_active DESC, updated_at DESC LIMIT 1").fetchone()
        return _row_to_profile(row, include_secret=include_secret, strict_offline=strict_offline) if row else None
    finally:
        conn.close()


def upsert_model_profile(
    payload: Dict[str, Any],
    strict_offline: bool = False,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    import model_adapter

    mode = str(payload.get("mode") or "local").strip().lower()
    if mode not in {"local", "cloud_cn", "cloud_global"}:
        raise ValueError(f"不支持的模型模式：{mode}")
    provider = str(payload.get("provider") or ("ollama" if mode == "local" else "open_gateway")).strip().lower()
    api_base = str(payload.get("api_base") or "").strip()
    model_name = str(payload.get("model_name") or "").strip()
    if not api_base:
        raise ValueError("接口地址 (api_base) 不能为空")
    if not model_name:
        raise ValueError("模型名称 (model_name) 不能为空")

    context_profile = str(payload.get("context_profile") or "auto").strip().lower()
    if context_profile not in model_adapter.CONTEXT_PROFILES:
        context_profile = "auto"

    has_effort_in_payload = "reasoning_effort" in payload and payload.get("reasoning_effort") is not None
    req_effort = model_adapter.normalize_reasoning_effort(payload.get("reasoning_effort", "auto"))
    has_enabled_in_payload = "enabled_models" in payload and payload.get("enabled_models") is not None
    req_enabled = _normalize_enabled_models(payload.get("enabled_models")) if has_enabled_in_payload else []
    has_check_status_in_payload = "last_check_status" in payload

    name = str(payload.get("name") or "").strip()[:80]
    if not name:
        preset_name = model_adapter.PRESET_MAP.get(provider, {}).get("name", provider)
        effort_badge = model_adapter.REASONING_EFFORTS.get(req_effort, {}).get("badge", "")
        suffix = f" [{effort_badge}]" if effort_badge else ""
        name = f"{preset_name} · {model_name}{suffix}"[:80]

    pid = str(payload.get("id") or "").strip()
    source_pid = str(payload.get("source_profile_id") or "").strip()
    if not pid:
        ensure_default_profile_from_config(db_path=db_path)
    now = time.time()

    conn = _connect(db_path)
    try:
        existing = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (pid,)).fetchone() if pid else None
        raw_key = payload.get("api_key", "__KEEP__")
        if existing:
            ex_keys = set(existing.keys())
            if raw_key in (None, "__KEEP__"):
                api_key = existing["api_key"] or ""
            else:
                api_key = str(raw_key).strip()
            existing_effort = existing["reasoning_effort"] if "reasoning_effort" in ex_keys else "auto"
            reasoning_effort = req_effort if has_effort_in_payload else model_adapter.normalize_reasoning_effort(existing_effort)
            existing_enabled = _normalize_enabled_models(existing["enabled_models"] if "enabled_models" in ex_keys else "[]")
            enabled_models = req_enabled if has_enabled_in_payload else existing_enabled

            conn_changed = (api_base != (existing["api_base"] or "")) or (api_key != (existing["api_key"] or ""))
            if has_check_status_in_payload:
                last_check_status = _normalize_check_status(payload.get("last_check_status"))
                last_check_ms = float(payload.get("last_check_ms") or 0.0)
                last_check_at = float(payload.get("last_check_at") or (now if last_check_status else 0.0))
            elif conn_changed:
                last_check_status = ""
                last_check_ms = 0.0
                last_check_at = 0.0
            else:
                last_check_status = _normalize_check_status(existing["last_check_status"] if "last_check_status" in ex_keys else "")
                last_check_ms = float(existing["last_check_ms"] or 0.0) if "last_check_ms" in ex_keys else 0.0
                last_check_at = float(existing["last_check_at"] or 0.0) if "last_check_at" in ex_keys else 0.0

            set_active = bool(payload.get("is_active", existing["is_active"]))
            with conn:
                if set_active:
                    conn.execute("UPDATE model_profiles SET is_active = 0")
                conn.execute(
                    """
                    UPDATE model_profiles
                    SET name = ?, mode = ?, provider = ?, api_base = ?, api_key = ?,
                        model_name = ?, context_profile = ?, reasoning_effort = ?,
                        enabled_models = ?, last_check_status = ?, last_check_ms = ?, last_check_at = ?,
                        is_active = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        mode,
                        provider,
                        api_base,
                        api_key,
                        model_name,
                        context_profile,
                        reasoning_effort,
                        json.dumps(enabled_models, ensure_ascii=False),
                        last_check_status,
                        last_check_ms,
                        last_check_at,
                        1 if set_active else 0,
                        now,
                        pid,
                    ),
                )
        else:
            pid = pid or uuid.uuid4().hex[:12]
            if raw_key in (None, "__KEEP__"):
                api_key = ""
                if source_pid:
                    src_row = conn.execute("SELECT api_key FROM model_profiles WHERE id = ?", (source_pid,)).fetchone()
                    if src_row:
                        api_key = src_row["api_key"] or ""
            else:
                api_key = str(raw_key).strip()
            reasoning_effort = req_effort
            enabled_models = req_enabled if has_enabled_in_payload else ([model_name] if model_name else [])
            last_check_status = _normalize_check_status(payload.get("last_check_status")) if has_check_status_in_payload else ""
            last_check_ms = float(payload.get("last_check_ms") or 0.0) if has_check_status_in_payload else 0.0
            last_check_at = float(payload.get("last_check_at") or (now if last_check_status else 0.0)) if has_check_status_in_payload else 0.0
            cnt = int(conn.execute("SELECT COUNT(*) FROM model_profiles").fetchone()[0])
            set_active = bool(payload.get("is_active", cnt == 0))
            with conn:
                if set_active:
                    conn.execute("UPDATE model_profiles SET is_active = 0")
                conn.execute(
                    """
                    INSERT INTO model_profiles
                        (id, name, mode, provider, api_base, api_key, model_name, context_profile, reasoning_effort,
                         enabled_models, last_check_status, last_check_ms, last_check_at, is_active, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        name,
                        mode,
                        provider,
                        api_base,
                        api_key,
                        model_name,
                        context_profile,
                        reasoning_effort,
                        json.dumps(enabled_models, ensure_ascii=False),
                        last_check_status,
                        last_check_ms,
                        last_check_at,
                        1 if set_active else 0,
                        now,
                    ),
                )
        row = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (pid,)).fetchone()
        return _row_to_profile(row, include_secret=False, strict_offline=strict_offline)
    finally:
        conn.close()


def update_profile_check_status(
    profile_id: str,
    status: str,
    latency_ms: float = 0.0,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """更新指定模型通道的最近一次联通探测结果（绿/黄/红灯与耗时）。"""
    if not profile_id:
        return None
    norm_status = _normalize_check_status(status)
    now = time.time() if norm_status else 0.0
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT id FROM model_profiles WHERE id = ?", (profile_id,)).fetchone()
        if not row:
            return None
        with conn:
            conn.execute(
                "UPDATE model_profiles SET last_check_status = ?, last_check_ms = ?, last_check_at = ? WHERE id = ?",
                (norm_status, float(latency_ms or 0.0), now, profile_id),
            )
        updated = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (profile_id,)).fetchone()
        return _row_to_profile(updated, include_secret=False) if updated else None
    finally:
        conn.close()


def quick_switch_model(
    profile_id: Optional[str] = None,
    model_name: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    cfg_path=None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """主界面极速切换当前模型名与思考强度（可选同时切换通道），实时落盘 SQLite 与 config.ini。"""
    import config_io
    import model_adapter

    ensure_default_profile_from_config(db_path=db_path)
    conn = _connect(db_path)
    try:
        if profile_id:
            row = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (profile_id,)).fetchone()
        else:
            row = conn.execute("SELECT * FROM model_profiles ORDER BY is_active DESC, updated_at DESC LIMIT 1").fetchone()
        if not row:
            return None

        pid = row["id"]
        ex_keys = set(row.keys())
        new_model = str(model_name).strip() if (model_name is not None and str(model_name).strip()) else row["model_name"]
        cur_effort = row["reasoning_effort"] if "reasoning_effort" in ex_keys else "auto"
        new_effort = (
            model_adapter.normalize_reasoning_effort(reasoning_effort)
            if (reasoning_effort is not None and str(reasoning_effort).strip() != "")
            else model_adapter.normalize_reasoning_effort(cur_effort)
        )
        now = time.time()
        with conn:
            conn.execute("UPDATE model_profiles SET is_active = 0")
            conn.execute(
                """
                UPDATE model_profiles
                SET model_name = ?, reasoning_effort = ?, is_active = 1, updated_at = ?
                WHERE id = ?
                """,
                (new_model, new_effort, now, pid),
            )
        updated = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (pid,)).fetchone()
    finally:
        conn.close()

    cur_cfg = model_adapter.load_model_settings(config_io.load_config(cfg_path))
    model_adapter.save_model_settings(
        {
            "mode": updated["mode"],
            "provider": updated["provider"],
            "api_base": updated["api_base"],
            "api_key": updated["api_key"] or "",
            "model_name": updated["model_name"],
            "context_profile": updated["context_profile"] or "auto",
            "reasoning_effort": new_effort,
            "strict_offline": cur_cfg["strict_offline"],
            "prompt_preset": cur_cfg["prompt_preset"],
            "custom_system_prompt": cur_cfg["custom_system_prompt"],
        },
        cfg_path=cfg_path,
    )
    return _row_to_profile(updated, include_secret=False, strict_offline=cur_cfg["strict_offline"])


def activate_model_profile(
    profile_id: str,
    cfg_path=None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """切换活跃模型档位，并同步持久化到 config.ini [AI_MODEL]。"""
    import config_io
    import model_adapter

    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (profile_id,)).fetchone()
        if not row:
            return None
        with conn:
            conn.execute("UPDATE model_profiles SET is_active = 0")
            conn.execute("UPDATE model_profiles SET is_active = 1, updated_at = ? WHERE id = ?", (time.time(), profile_id))
        updated = conn.execute("SELECT * FROM model_profiles WHERE id = ?", (profile_id,)).fetchone()
    finally:
        conn.close()

    cur_cfg = model_adapter.load_model_settings(config_io.load_config(cfg_path))
    updated_effort = updated["reasoning_effort"] if "reasoning_effort" in set(updated.keys()) else "auto"
    model_adapter.save_model_settings(
        {
            "mode": updated["mode"],
            "provider": updated["provider"],
            "api_base": updated["api_base"],
            "api_key": updated["api_key"] or "",
            "model_name": updated["model_name"],
            "context_profile": updated["context_profile"] or "auto",
            "reasoning_effort": model_adapter.normalize_reasoning_effort(updated_effort),
            "strict_offline": cur_cfg["strict_offline"],
            "prompt_preset": cur_cfg["prompt_preset"],
            "custom_system_prompt": cur_cfg["custom_system_prompt"],
        },
        cfg_path=cfg_path,
    )
    return _row_to_profile(updated, include_secret=False, strict_offline=cur_cfg["strict_offline"])


def delete_model_profile(profile_id: str, db_path: Optional[Path] = None) -> bool:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT is_active FROM model_profiles WHERE id = ?", (profile_id,)).fetchone()
        if not row:
            return False
        was_active = bool(row["is_active"])
        with conn:
            conn.execute("DELETE FROM model_profiles WHERE id = ?", (profile_id,))
            if was_active:
                nxt = conn.execute("SELECT id FROM model_profiles ORDER BY updated_at DESC LIMIT 1").fetchone()
                if nxt:
                    conn.execute("UPDATE model_profiles SET is_active = 1 WHERE id = ?", (nxt["id"],))
        return True
    finally:
        conn.close()


def topic_overrides(paths):
    """Read only the bounded catalog page, even on older SQLite builds."""
    conn = _connect()
    try:
        result = {}
        paths = list(paths)
        for start in range(0, len(paths), 500):
            batch = paths[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            result.update(conn.execute(
                f"SELECT source, topic FROM topic_overrides WHERE source IN ({placeholders})", batch
            ))
        return result
    finally:
        conn.close()


def save_topic(source: str, topic: str):
    conn = _connect()
    try:
        with conn:
            if topic:
                conn.execute("INSERT OR REPLACE INTO topic_overrides VALUES (?, ?)", (source, topic))
            else:
                conn.execute("DELETE FROM topic_overrides WHERE source=?", (source,))
    finally:
        conn.close()


def save_task(task_id, version, snapshot, closed=False):
    """Optimistic writes prevent another window from silently replacing a task."""
    conn = _connect()
    try:
        with conn:
            raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
            now = time.time()
            values = (snapshot["title"][:120], snapshot.get("chatId", ""), raw, int(closed), now, task_id)
            if version == 0:
                changed = conn.execute(
                    "INSERT OR IGNORE INTO task_tabs(title,chat_id,snapshot,closed,updated,id,version) VALUES(?,?,?,?,?,?,1)",
                    values)
            else:
                changed = conn.execute(
                    "UPDATE task_tabs SET title=?,chat_id=?,snapshot=?,closed=?,updated=?,version=version+1 "
                    "WHERE id=? AND version=?", (*values, version))
            return version + 1 if changed.rowcount else None
    finally:
        conn.close()


def load_tasks(task_id=None):
    conn = _connect()
    try:
        if task_id:
            row = conn.execute("SELECT version,snapshot FROM task_tabs WHERE id=?", (task_id,)).fetchone()
            return {"version": row["version"], "snapshot": json.loads(row["snapshot"])} if row else None
        return [dict(r) for r in conn.execute(
            "SELECT id,title,chat_id,updated,closed FROM task_tabs ORDER BY updated DESC,id")]
    finally:
        conn.close()


def finish_search(hid, results=None):
    conn = _connect()
    try:
        with conn:
            conn.execute("UPDATE search_history SET hit_count=?,search_ms=?,status=? WHERE id=?",
                         (len(results["results"]) if results else 0, results.get("search_ms", 0) if results else 0,
                          "complete" if results else "failed", hid))
    finally:
        conn.close()


def search_settings(hid):
    conn = _connect()
    try:
        row = conn.execute("SELECT settings FROM search_history WHERE id=?", (hid,)).fetchone()
        return json.loads(row[0] or "{}") if row else None
    finally:
        conn.close()
