"""星空本地知识大脑 · 便签条与查找历史本地 SQLite 持久化存储 (workspace.db)。

特性：
- 数据存放于 STARSKY_DATA_DIR/brain_data/workspace.db（WAL 模式），重启或更换浏览器绝不丢失。
- 自动兼容迁移旧版 notes.json 数据（仅当 sticky_notes 为空且旧文件存在时迁移一次）。
- 完整支持便签分类归档、标签、关键词检索、置顶、来源溯源，以及查找历史收藏与归类回溯。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app_paths import get_notes_file, get_workspace_db_file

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
        "hit_count": int(row["hit_count"] or 0),
        "search_ms": round(float(row["search_ms"] or 0.0), 2),
        "category": row["category"] or "默认",
        "starred": bool(row["starred"]),
        "created_at": float(row["created_at"]),
    }


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = db_path if db_path is not None else get_workspace_db_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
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
        """
    )
    conn.commit()
    _maybe_migrate_legacy_notes_json(conn)
    return conn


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
            conn.execute(
                """
                INSERT INTO sticky_notes
                    (id, title, content, category, tags, color, pinned, source_ref, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    (id, query, mode, scope_summary, hit_count, search_ms, category, starred, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (hid, q[:300], m, (scope_summary or "")[:120], int(hit_count), round(float(search_ms), 2), cat, now),
            )
            # 保留最近 200 条非收藏历史，避免无限膨胀
            conn.execute(
                """
                DELETE FROM search_history
                WHERE starred = 0 AND id NOT IN (
                    SELECT id FROM search_history WHERE starred = 0 ORDER BY created_at DESC LIMIT 200
                )
                """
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
) -> Dict[str, Any]:
    conn = _connect(db_path)
    try:
        clauses: List[str] = []
        params: List[Any] = []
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
            f"SELECT * FROM search_history {where} ORDER BY starred DESC, created_at DESC LIMIT ?",
            [*params, lim],
        ).fetchall()
        items = [_row_to_history(r) for r in rows]

        cat_rows = conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM search_history GROUP BY category ORDER BY cnt DESC, category ASC"
        ).fetchall()
        categories = [{"name": r["category"] or "默认", "count": int(r["cnt"])} for r in cat_rows]
        return {"history": items, "categories": categories, "total": len(items)}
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


def clear_search_history(keep_starred: bool = False, db_path: Optional[Path] = None) -> int:
    conn = _connect(db_path)
    try:
        with conn:
            if keep_starred:
                cur = conn.execute("DELETE FROM search_history WHERE starred = 0")
            else:
                cur = conn.execute("DELETE FROM search_history")
            return cur.rowcount
    finally:
        conn.close()
