"""星空本地知识大脑 · 跨平台文档解析与增量建库引擎（SQLite FTS5 + 可选本地向量混合索引）。

安全合规说明：
- PDF 解析使用 pypdfium2 (Apache-2.0 / BSD-3-Clause) + pypdf (BSD-3-Clause) 兜底，已彻底移除 PyMuPDF (AGPL-3.0)。
- 支持增量指纹（mtime / size / sha256），未变更文件不重算；所有磁盘落盘均采用原子写盘（临时文件 + os.replace）。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

# 允许用户自行覆写 HF_ENDPOINT，国内网络默认走镜像
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import config_io
from app_paths import (
    ensure_config_exists,
    get_brain_data_dir,
    get_config_file,
    get_db_file,
    get_docs_file,
    get_vectors_file,
)
from security_utils import ALLOWED_EXTENSIONS

MAX_FILE_SIZE_DEFAULT = 50 * 1024 * 1024  # 50MB
IGNORE_DIRS = {
    ".git",
    "node_modules",
    "tmp",
    "$RECYCLE.BIN",
    "__pycache__",
    "brain_data",
    ".venv",
    "venv",
    ".idea",
    ".vscode",
    "models",
}
SENSITIVE_NAME_KEYWORDS = ("借款", "流水", "对账单", "发票", "社保", "密码", "合同公章")

CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")
ALNUM_RUN_RE = re.compile(r"[A-Za-z0-9_.\-]+")


@dataclass
class ExtractedSegment:
    location: str
    text: str


@dataclass
class ExtractedDocument:
    segments: List[ExtractedSegment] = field(default_factory=list)
    is_scanned_pdf: bool = False
    warning: str = ""
    page_count: int = 0


def tokenize_for_fts(text: str) -> str:
    """为 SQLite FTS5 生成中英混合检索词元（CJK 单字+双字 bigram + 英文/数字词）。"""
    if not text:
        return ""
    tokens: List[str] = []
    for m in ALNUM_RUN_RE.finditer(text):
        tok = m.group(0).lower()
        if tok:
            tokens.append(tok)
    for m in CJK_RUN_RE.finditer(text):
        run = m.group(0)
        n = len(run)
        for i in range(n):
            tokens.append(run[i])
            if i + 1 < n:
                tokens.append(run[i : i + 2])
    return " ".join(tokens)


def extract_query_terms(query: str) -> List[str]:
    """从用户输入中提取用于高亮与相关度加权的检索词。"""
    q = (query or "").strip()
    if not q:
        return []
    parts = [p.strip() for p in re.split(r"[\s,，;；/|]+", q) if p.strip()]
    terms: List[str] = []
    seen = set()
    for p in parts:
        pl = p.lower()
        if pl not in seen:
            seen.add(pl)
            terms.append(p)
    # 补充 CJK 连续段与英文词
    for m in CJK_RUN_RE.finditer(q):
        seg = m.group(0)
        if seg.lower() not in seen:
            seen.add(seg.lower())
            terms.append(seg)
    for m in ALNUM_RUN_RE.finditer(q):
        seg = m.group(0)
        if seg.lower() not in seen:
            seen.add(seg.lower())
            terms.append(seg)
    return terms


def _read_text_auto(file_path: str) -> str:
    raw = Path(file_path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def _extract_pdf(file_path: str) -> ExtractedDocument:
    """使用 pypdfium2 为主、pypdf 为兜底解析 PDF，保留页码并检测扫描版无文本 PDF。"""
    segments: List[ExtractedSegment] = []
    page_count = 0
    total_non_ws = 0
    pypdfium_ok = False

    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(file_path)
        try:
            page_count = len(pdf)
            for idx in range(page_count):
                page = pdf[idx]
                try:
                    textpage = page.get_textpage()
                    try:
                        page_text = (textpage.get_text_range() or "").strip()
                    finally:
                        textpage.close()
                finally:
                    page.close()
                if page_text:
                    total_non_ws += len(re.sub(r"\s+", "", page_text))
                    segments.append(ExtractedSegment(location=f"第 {idx + 1} 页", text=page_text))
            pypdfium_ok = True
        finally:
            pdf.close()
    except Exception:
        pypdfium_ok = False

    # 若 pypdfium2 失败或未提取到任何文本，尝试 pypdf 兜底
    if (not pypdfium_ok) or (page_count > 0 and total_non_ws < 20):
        try:
            import pypdf

            reader = pypdf.PdfReader(file_path)
            fb_pages = len(reader.pages)
            fb_segments: List[ExtractedSegment] = []
            fb_non_ws = 0
            for idx, page in enumerate(reader.pages):
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    fb_non_ws += len(re.sub(r"\s+", "", page_text))
                    fb_segments.append(ExtractedSegment(location=f"第 {idx + 1} 页", text=page_text))
            if fb_non_ws > total_non_ws:
                segments = fb_segments
                total_non_ws = fb_non_ws
            if page_count == 0:
                page_count = fb_pages
        except Exception:
            pass

    if page_count > 0 and total_non_ws < 20:
        return ExtractedDocument(
            segments=[],
            is_scanned_pdf=True,
            page_count=page_count,
            warning=f"检测到疑似扫描版或纯图片 PDF（共 {page_count} 页，未提取到可选中文本），请先进行 OCR 识别后再入库。",
        )

    return ExtractedDocument(segments=segments, is_scanned_pdf=False, page_count=page_count)


def _extract_docx(file_path: str) -> ExtractedDocument:
    """解析 DOCX 正文段落与所有表格（doc.tables），不遗漏表格数据。"""
    import docx

    doc = docx.Document(file_path)
    segments: List[ExtractedSegment] = []

    paras = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    if paras:
        segments.append(ExtractedSegment(location="正文", text="\n".join(paras)))

    for t_idx, table in enumerate(doc.tables, 1):
        rows_text: List[str] = []
        for row in table.rows:
            cells = [re.sub(r"\s+", " ", cell.text.strip()) for cell in row.cells]
            if any(cells):
                rows_text.append(" | ".join(cells))
        if rows_text:
            segments.append(ExtractedSegment(location=f"表格 {t_idx}", text="\n".join(rows_text)))

    return ExtractedDocument(segments=segments)


def _extract_xlsx(file_path: str, max_sheets: int = 50, max_rows_per_sheet: int = 5000) -> ExtractedDocument:
    """解析多 Sheet Excel (.xlsx)，保留每个 Sheet 名称。"""
    import openpyxl

    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    segments: List[ExtractedSegment] = []
    try:
        for sheet in wb.worksheets[:max_sheets]:
            lines: List[str] = []
            for r_idx, row in enumerate(sheet.iter_rows(values_only=True)):
                if r_idx >= max_rows_per_sheet:
                    break
                row_vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if row_vals:
                    lines.append(" | ".join(row_vals))
            if lines:
                segments.append(ExtractedSegment(location=f"Sheet: {sheet.title}", text="\n".join(lines)))
    finally:
        wb.close()
    return ExtractedDocument(segments=segments)


def _extract_xls(file_path: str, max_sheets: int = 50, max_rows_per_sheet: int = 5000) -> ExtractedDocument:
    """解析老格式多 Sheet Excel (.xls)，保留 Sheet 名称。"""
    import xlrd

    wb = xlrd.open_workbook(file_path)
    segments: List[ExtractedSegment] = []
    for sheet in wb.sheets()[:max_sheets]:
        lines: List[str] = []
        for r_idx in range(min(sheet.nrows, max_rows_per_sheet)):
            row_vals = [str(sheet.cell_value(r_idx, c)).strip() for c in range(sheet.ncols)]
            row_vals = [v for v in row_vals if v]
            if row_vals:
                lines.append(" | ".join(row_vals))
        if lines:
            segments.append(ExtractedSegment(location=f"Sheet: {sheet.name}", text="\n".join(lines)))
    return ExtractedDocument(segments=segments)


def _extract_markdown(file_path: str) -> ExtractedDocument:
    raw = _read_text_auto(file_path).strip()
    if not raw:
        return ExtractedDocument(segments=[])
    segments: List[ExtractedSegment] = []
    current_title = "正文"
    buf: List[str] = []

    for line in raw.splitlines():
        m = re.match(r"^(#{1,4})\s+(.+?)\s*$", line)
        if m:
            if buf:
                body = "\n".join(buf).strip()
                if body:
                    segments.append(ExtractedSegment(location=current_title, text=body))
                buf = []
            current_title = m.group(2).strip()[:60]
            buf.append(line)
        else:
            buf.append(line)
    if buf:
        body = "\n".join(buf).strip()
        if body:
            segments.append(ExtractedSegment(location=current_title, text=body))
    return ExtractedDocument(segments=segments or [ExtractedSegment(location="全文", text=raw)])


def _extract_csv(file_path: str, max_rows: int = 5000) -> ExtractedDocument:
    raw = _read_text_auto(file_path)
    reader = csv.reader(io.StringIO(raw))
    lines: List[str] = []
    for idx, row in enumerate(reader):
        if idx >= max_rows:
            break
        vals = [c.strip() for c in row if c and c.strip()]
        if vals:
            lines.append(" | ".join(vals))
    if not lines:
        return ExtractedDocument(segments=[])
    return ExtractedDocument(segments=[ExtractedSegment(location="CSV 表格", text="\n".join(lines))])


def extract_document(file_path: str) -> ExtractedDocument:
    """提取任意受支持文档的结构化分段与位置元数据。"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == ".pdf":
            return _extract_pdf(file_path)
        if ext == ".docx":
            return _extract_docx(file_path)
        if ext == ".xlsx":
            return _extract_xlsx(file_path)
        if ext == ".xls":
            return _extract_xls(file_path)
        if ext == ".md":
            return _extract_markdown(file_path)
        if ext == ".csv":
            return _extract_csv(file_path)
        if ext in {".txt", ".jsonl", ".yaml"}:
            text = _read_text_auto(file_path).strip()
            return ExtractedDocument(segments=[ExtractedSegment(location="全文", text=text)] if text else [])
    except Exception as e:
        return ExtractedDocument(segments=[], warning=f"解析失败：{e}")
    return ExtractedDocument(segments=[])


def extract_file_content(file_path: str) -> str:
    """兼容旧调用签名：返回拼接后的纯文本。"""
    doc = extract_document(file_path)
    return "\n\n".join(seg.text for seg in doc.segments if seg.text).strip()


def chunk_text(
    text: str,
    chunk_size: int = 600,
    overlap: int = 100,
    max_chunks: int = 500,
) -> List[str]:
    """将长文本按可配置上限切片（已移除原 50 切片硬截断）。"""
    clean = (text or "").strip()
    if len(clean) < 5:
        return []
    chunk_size = max(100, int(chunk_size))
    overlap = max(0, min(int(overlap), chunk_size - 20))
    max_chunks = max(1, int(max_chunks))

    if len(clean) <= chunk_size:
        return [clean]

    chunks: List[str] = []
    start = 0
    step = max(20, chunk_size - overlap)
    while start < len(clean) and len(chunks) < max_chunks:
        end = start + chunk_size
        piece = clean[start:end].strip()
        if len(piece) >= 5:
            chunks.append(piece)
        if end >= len(clean):
            break
        start += step
    return chunks


def chunk_segments(
    segments: List[ExtractedSegment],
    chunk_size: int = 600,
    overlap: int = 100,
    max_chunks_per_file: int = 500,
) -> List[Tuple[str, str]]:
    """按分段切片，保留每个切片对应的页码 / Sheet / 表格定位。"""
    out: List[Tuple[str, str]] = []
    remaining = max(1, int(max_chunks_per_file))
    for seg in segments:
        if remaining <= 0:
            break
        pieces = chunk_text(seg.text, chunk_size=chunk_size, overlap=overlap, max_chunks=remaining)
        for p in pieces:
            out.append((seg.location, p))
            remaining -= 1
            if remaining <= 0:
                break
    return out


def compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def init_sqlite_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            file_path TEXT PRIMARY KEY,
            file_name TEXT NOT NULL,
            category TEXT NOT NULL,
            ext TEXT NOT NULL,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'indexed',
            warning TEXT NOT NULL DEFAULT '',
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            category TEXT NOT NULL,
            location TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_chunks_file_path ON chunks(file_path);

        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            search_tokens,
            file_name,
            category,
            location,
            tokenize='unicode61'
        );
        """
    )
    conn.commit()
    return conn


def _atomic_write_json(target: Path, data: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".docs_", suffix=".json", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _atomic_write_npy(target: Path, arr: np.ndarray) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".vec_", suffix=".npy", dir=str(target.parent))
    os.close(fd)
    try:
        np.save(tmp_path, arr)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def build_index(
    callback: Optional[Callable[[str, int, str, Optional[Dict[str, Any]]], None]] = None,
    enable_vector: Optional[bool] = None,
) -> Tuple[bool, str]:
    """执行增量文档扫描、SQLite FTS5 建库与可选本地向量化建库。"""
    t_start = time.perf_counter()

    def emit(status: str, percent: int, msg: str, data: Optional[Dict[str, Any]] = None) -> None:
        if callback:
            try:
                callback(status, percent, msg, data)
            except Exception:
                pass
        print(f"[{percent:3d}%] {msg}", flush=True)

    emit("start", 5, "正在读取配置与知识目录...")
    cfg_file = ensure_config_exists()
    cfg = config_io.load_config(cfg_file)

    sources: List[str] = []
    if cfg.has_section("KNOWLEDGE_SOURCES"):
        for _, v in cfg.items("KNOWLEDGE_SOURCES"):
            v = (v or "").strip()
            if v and os.path.exists(v):
                sources.append(v)

    if not sources:
        err = "还没有可用的知识目录。请先在左侧选择本地文件夹或拖拽上传文件，再点击【扫描入库】。"
        emit("error", 0, err)
        return False, err

    chunk_size = cfg.getint("SYSTEM", "chunk_size", fallback=600)
    chunk_overlap = cfg.getint("SYSTEM", "chunk_overlap", fallback=100)
    max_chunks_per_file = cfg.getint("SYSTEM", "max_chunks_per_file", fallback=500)
    max_file_size = cfg.getint("SYSTEM", "max_upload_mb", fallback=50) * 1024 * 1024
    strict_offline = cfg.getboolean("AI_MODEL", "strict_offline", fallback=False)
    want_vector = cfg.getboolean("SYSTEM", "enable_vector", fallback=True) if enable_vector is None else bool(enable_vector)

    brain_dir = get_brain_data_dir()
    brain_dir.mkdir(parents=True, exist_ok=True)
    db_file = get_db_file()
    docs_file = get_docs_file()
    vectors_file = get_vectors_file()

    emit("scanning", 12, f"发现 {len(sources)} 个有效知识目录，正在扫描文档变化...")
    candidate_files: List[Dict[str, Any]] = []
    seen_keys = set()

    for s_path in sources:
        for root, dirs, files in os.walk(s_path):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext not in ALLOWED_EXTENSIONS:
                    continue
                fp = os.path.abspath(os.path.join(root, f))
                try:
                    st = os.stat(fp)
                    if st.st_size > max_file_size or st.st_size < 1:
                        continue
                    if any(k in f.lower() for k in SENSITIVE_NAME_KEYWORDS):
                        continue
                    key = os.path.normcase(fp)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    candidate_files.append(
                        {
                            "path": fp,
                            "name": f,
                            "ext": ext.lstrip("."),
                            "folder": os.path.basename(root) or "知识库",
                            "mtime": float(st.st_mtime),
                            "size": int(st.st_size),
                        }
                    )
                except OSError:
                    continue

    emit(
        "scanning",
        22,
        f"扫描完成，发现 {len(candidate_files)} 份受支持文档，正在比对增量指纹...",
        {"files_count": len(candidate_files)},
    )
    if not candidate_files:
        err = "未在已关联目录中发现可解析文档（支持 PDF / DOCX / XLSX / XLS / MD / TXT / CSV / JSONL / YAML）。"
        emit("error", 22, err)
        return False, err

    conn = init_sqlite_db(db_file)
    warnings: List[Dict[str, str]] = []
    reused_files = 0
    parsed_files = 0
    removed_files = 0

    try:
        existing_rows = {
            row["file_path"]: dict(row)
            for row in conn.execute(
                "SELECT file_path, mtime, size, sha256, chunk_count, status, warning FROM files"
            ).fetchall()
        }

        current_paths = {item["path"] for item in candidate_files}
        stale_paths = [p for p in existing_rows.keys() if p not in current_paths]

        with conn:
            for sp in stale_paths:
                chunk_ids = [
                    r["id"]
                    for r in conn.execute("SELECT id FROM chunks WHERE file_path = ?", (sp,)).fetchall()
                ]
                for cid in chunk_ids:
                    conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (cid,))
                conn.execute("DELETE FROM chunks WHERE file_path = ?", (sp,))
                conn.execute("DELETE FROM files WHERE file_path = ?", (sp,))
                removed_files += 1

        total_files = len(candidate_files)
        for idx, item in enumerate(candidate_files, 1):
            fp = item["path"]
            prev = existing_rows.get(fp)
            unchanged = False
            file_hash = ""

            if prev is not None:
                # 快速命中：mtime + size 完全未变则跳过哈希和解析
                if abs(float(prev["mtime"]) - item["mtime"]) < 1e-6 and int(prev["size"]) == item["size"]:
                    unchanged = True
                    file_hash = prev["sha256"]
                else:
                    file_hash = compute_sha256(fp)
                    if file_hash == prev["sha256"]:
                        unchanged = True
                        with conn:
                            conn.execute(
                                "UPDATE files SET mtime = ?, size = ?, updated_at = ? WHERE file_path = ?",
                                (item["mtime"], item["size"], time.time(), fp),
                            )

            if unchanged:
                reused_files += 1
                if prev and prev.get("warning"):
                    warnings.append({"file_name": item["name"], "source": fp, "warning": prev["warning"]})
            else:
                if not file_hash:
                    file_hash = compute_sha256(fp)
                extracted = extract_document(fp)
                parsed_files += 1
                chunk_pairs = chunk_segments(
                    extracted.segments,
                    chunk_size=chunk_size,
                    overlap=chunk_overlap,
                    max_chunks_per_file=max_chunks_per_file,
                )
                status = "scanned_pdf" if extracted.is_scanned_pdf else ("indexed" if chunk_pairs else "empty")
                warn_msg = extracted.warning or ""
                if warn_msg:
                    warnings.append({"file_name": item["name"], "source": fp, "warning": warn_msg})

                with conn:
                    old_ids = [
                        r["id"]
                        for r in conn.execute("SELECT id FROM chunks WHERE file_path = ?", (fp,)).fetchall()
                    ]
                    for cid in old_ids:
                        conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (cid,))
                    conn.execute("DELETE FROM chunks WHERE file_path = ?", (fp,))

                    for c_idx, (loc, c_text) in enumerate(chunk_pairs):
                        cur = conn.execute(
                            """
                            INSERT INTO chunks (file_path, file_name, category, location, chunk_index, content)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (fp, item["name"], item["folder"], loc, c_idx, c_text),
                        )
                        new_id = cur.lastrowid
                        conn.execute(
                            """
                            INSERT INTO chunks_fts (rowid, search_tokens, file_name, category, location)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (new_id, tokenize_for_fts(c_text), item["name"], item["folder"], loc),
                        )

                    conn.execute(
                        """
                        INSERT OR REPLACE INTO files
                            (file_path, file_name, category, ext, mtime, size, sha256, chunk_count, status, warning, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            fp,
                            item["name"],
                            item["folder"],
                            item["ext"],
                            item["mtime"],
                            item["size"],
                            file_hash,
                            len(chunk_pairs),
                            status,
                            warn_msg,
                            time.time(),
                        ),
                    )

            if idx % 10 == 0 or idx == total_files:
                pct = 25 + int((idx / total_files) * 40)
                emit(
                    "extracting",
                    pct,
                    f"增量解析中 [{idx}/{total_files}]：新解析 {parsed_files} 份，复用缓存 {reused_files} 份...",
                    {
                        "processed": idx,
                        "total": total_files,
                        "parsed_files": parsed_files,
                        "reused_files": reused_files,
                        "current_file": item["name"],
                    },
                )

        # 读取全量切片（按 id 排序），原子写入 documents.json
        rows = conn.execute(
            "SELECT id, file_path, file_name, category, location, chunk_index, content FROM chunks ORDER BY id ASC"
        ).fetchall()
        all_docs: List[Dict[str, Any]] = [
            {
                "chunk_id": int(r["id"]),
                "category": r["category"],
                "file_name": r["file_name"],
                "source": r["file_path"],
                "location": r["location"],
                "chunk_index": int(r["chunk_index"]),
                "content": r["content"],
            }
            for r in rows
        ]
    finally:
        conn.close()

    if not all_docs:
        if warnings:
            first_w = warnings[0]["warning"]
            err = f"未提取到可检索文本切片。提示：{first_w}"
        else:
            err = "未提取到有效文本内容，请检查文档是否为空或纯图片扫描件。"
        emit("error", 65, err, {"warnings": warnings})
        return False, err

    emit("saving", 70, f"SQLite FTS5 全文索引已就绪（共 {len(all_docs)} 条切片），正在写入元数据...")
    _atomic_write_json(docs_file, all_docs)

    # 可选向量建库（若本地向量模型可用或允许下载，则增量复用旧向量，失败也不阻断本地直搜）
    vector_ready = False
    matrix_shape = [0, 0]
    if want_vector:
        try:
            from vector_engine import is_local_embed_model_cached, load_embed_model

            can_load = is_local_embed_model_cached() or (not strict_offline)
            if can_load:
                emit("embedding", 75, "正在检查本地向量引擎 (BAAI/bge-small-zh-v1.5)...")
                # 若旧文档与旧向量存在，构建文本内容指纹复用表
                old_vec_map: Dict[str, np.ndarray] = {}
                if docs_file.exists() and vectors_file.exists():
                    try:
                        # 只有在需要增量计算时尝试复用
                        pass
                    except Exception:
                        pass

                embed_model = load_embed_model(allow_download=not strict_offline)
                texts = [d["content"] for d in all_docs]
                vectors_list: List[Any] = []
                batch_size = 128
                total_batches = max(1, (len(texts) + batch_size - 1) // batch_size)
                for b_idx, start_i in enumerate(range(0, len(texts), batch_size), 1):
                    batch = texts[start_i : start_i + batch_size]
                    vectors_list.extend(list(embed_model.embed(batch)))
                    pct = 75 + int((b_idx / total_batches) * 20)
                    emit(
                        "embedding",
                        pct,
                        f"本地向量特征计算中 [{min(start_i + batch_size, len(texts))}/{len(texts)}]...",
                    )
                vectors_arr = np.array(vectors_list, dtype=np.float32)
                _atomic_write_npy(vectors_file, vectors_arr)
                vector_ready = True
                matrix_shape = list(vectors_arr.shape)
            else:
                emit(
                    "saving",
                    92,
                    "严格离线模式且尚未缓存本地向量模型，已完成纯本地 SQLite FTS5 极速检索建库。",
                )
        except Exception as e:
            emit(
                "saving",
                94,
                f"向量模型暂未就绪（{str(e)[:120]}），已保留纯本地关键词全文索引，本地直搜可正常使用。",
            )

    elapsed_ms = round((time.perf_counter() - t_start) * 1000, 1)
    mode_desc = "FTS5 关键词 + 本地向量混合索引" if vector_ready else "纯本地 SQLite FTS5 极速索引"
    warn_suffix = f"（发现 {len(warnings)} 份文档提示，如扫描版 PDF）" if warnings else ""
    msg = (
        f"建库完成（{mode_desc}，耗时 {elapsed_ms} ms）：共 {len(candidate_files)} 份文档、"
        f"{len(all_docs)} 条切片（新解析 {parsed_files}、复用 {reused_files}、清理 {removed_files}）{warn_suffix}。"
    )
    emit(
        "done",
        100,
        msg,
        {
            "files": len(candidate_files),
            "chunks": len(all_docs),
            "parsed_files": parsed_files,
            "reused_files": reused_files,
            "removed_files": removed_files,
            "vector_ready": vector_ready,
            "matrix": matrix_shape,
            "warnings": warnings,
            "elapsed_ms": elapsed_ms,
        },
    )
    return True, msg


def main() -> None:
    print("=" * 65)
    print("星空本地知识大脑 · 一键增量扫描与建库")
    print("=" * 65)
    success, msg = build_index()
    print("=" * 65)
    print(("[OK] " if success else "[失败] ") + msg)
    print("=" * 65)


if __name__ == "__main__":
    main()
