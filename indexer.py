"""星空本地知识大脑 · 跨平台文档解析与增量建库引擎（SQLite FTS5 + 可选本地向量混合索引）。

安全合规说明：
- PDF 解析使用 pypdfium2 (Apache-2.0 / BSD-3-Clause) + pypdf (BSD-3-Clause) 兜底，已彻底移除 PyMuPDF (AGPL-3.0)。
- 支持增量指纹（mtime / size / sha256），未变更文件不重算；所有磁盘落盘均采用原子写盘（临时文件 + os.replace）。
"""
from __future__ import annotations

import csv
import hashlib
import html as html_mod
from html.parser import HTMLParser
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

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
from security_utils import ALLOWED_EXTENSIONS, DEFAULT_KNOWLEDGE_EXTENSIONS, OPTIONAL_DEV_EXTENSIONS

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
    # 系统目录与常见缓存目录（跨 macOS / Windows 保护）
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "ProgramData",
    "AppData",
    "Library",
    "System",
    "Applications",
    "System Volume Information",
    "Recovery",
    "PerfLogs",
    "MSOCache",
    "WindowsApps",
    "Config.Msi",
    "$Windows.~BT",
    "$WinREAgent",
    "OneDriveTemp",
    "Caches",
    ".cache",
    ".npm",
    ".cargo",
    ".rustup",
    ".gradle",
    ".m2",
    "site-packages",
    "dist-packages",
    "__MACOSX",
    ".Spotlight-V100",
    ".Trashes",
    ".fseventsd",
    ".TemporaryItems",
    # 程序回执、开发工具运行态与构建/日志碎片目录
    "receipts",
    ".orca",
    ".cursor",
    ".codex",
    ".gemini",
    "logs",
    "log",
    "coverage",
    "dist",
    "build",
    "__snapshots__",
}
IGNORE_DIRS_LOWER = {d.lower() for d in IGNORE_DIRS}
SENSITIVE_NAME_KEYWORDS = ("借款", "流水", "对账单", "发票", "社保", "密码", "合同公章")
SCAN_REPORT_ITEM_LIMIT = 200

CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")
ALNUM_RUN_RE = re.compile(r"[A-Za-z0-9_.\-]+")
HASH_UUID_TOKEN_RE = re.compile(
    r"\b(?:sha(?:256|512|1):[0-9a-f]{16,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{24,})\b",
    re.IGNORECASE,
)
NON_HEX_WORD_RE = re.compile(r"\b(?=[a-z]*[g-z])[a-z]{4,}\b", re.IGNORECASE)


def is_hash_or_uuid_noise(text: str) -> bool:
    """识别几乎全由长哈希（sha256/md5）或 UUID 构成的程序运行回执/日志碎片。"""
    s = (text or "").strip()
    if len(s) < 32:
        return False
    cjk_chars = sum(len(m.group(0)) for m in CJK_RUN_RE.finditer(s))
    if cjk_chars >= 10:
        return False
    hash_matches = list(HASH_UUID_TOKEN_RE.finditer(s))
    if not hash_matches:
        return False
    hash_chars = sum(len(m.group(0)) for m in hash_matches)
    if len(hash_matches) < 2 and hash_chars < 48:
        return False
    alnum_chars = sum(1 for ch in s if ch.isalnum())
    if alnum_chars == 0:
        return False
    prose_words = len(NON_HEX_WORD_RE.findall(s))
    if prose_words >= 10:
        return False
    return (hash_chars / max(1, alnum_chars)) >= 0.58


@dataclass
class ExtractedSegment:
    location: str
    text: str


@dataclass
class ExtractedDocument:
    segments: List[ExtractedSegment] = field(default_factory=list)
    is_scanned_pdf: bool = False
    warning: str = ""
    error: str = ""
    page_count: int = 0


def _should_exclude_dir(
    dir_name: str,
    full_dir_path: str,
    source_root: str,
    custom_exclude_dirs: List[str],
) -> Tuple[bool, str]:
    """判断子目录是否应被跳过。返回 (should_skip, reason_code)。"""
    if not dir_name:
        return True, "system_or_hidden"
    if dir_name.startswith(".") or dir_name.lower() in IGNORE_DIRS_LOWER:
        return True, "system_or_hidden"
    try:
        if os.path.islink(full_dir_path):
            return True, "symlink"
    except OSError:
        return True, "symlink"

    if custom_exclude_dirs:
        try:
            rel_norm = os.path.relpath(full_dir_path, source_root).replace("\\", "/").strip("/").lower()
        except ValueError:
            rel_norm = ""
        full_norm = full_dir_path.replace("\\", "/").strip("/").lower()
        name_low = dir_name.lower()
        for rule in custom_exclude_dirs:
            rule_norm = rule.replace("\\", "/").strip("/").lower()
            if not rule_norm:
                continue
            if "/" in rule_norm:
                if (
                    rel_norm == rule_norm
                    or rel_norm.startswith(rule_norm + "/")
                    or f"/{rule_norm}/" in f"/{rel_norm}/"
                    or f"/{rule_norm}/" in f"/{full_norm}/"
                ):
                    return True, f"custom:{rule}"
            else:
                if name_low == rule_norm:
                    return True, f"custom:{rule}"
    return False, ""


def _make_empty_scan_report() -> Dict[str, Any]:
    return {
        "discovered_files": 0,
        "processed_files": 0,
        "indexed_files": 0,
        "parsed_files": 0,
        "reused_files": 0,
        "removed_files": 0,
        "cancelled": False,
        "counts": {
            "too_large": 0,
            "scanned_pdf": 0,
            "privacy_filtered": 0,
            "excluded_dirs": 0,
            "symlink_skipped": 0,
            "error": 0,
            "empty": 0,
        },
        "skipped": [],
        "failed": [],
        "retryable_files": [],
    }


def _record_skip(report: Dict[str, Any], reason_code: str, file_name: str, source: str, reason: str) -> None:
    if reason_code in report["counts"]:
        report["counts"][reason_code] += 1
    if len(report["skipped"]) < SCAN_REPORT_ITEM_LIMIT:
        report["skipped"].append(
            {
                "file_name": file_name,
                "source": source,
                "reason_code": reason_code,
                "reason": reason,
            }
        )


def _record_failure(report: Dict[str, Any], file_name: str, source: str, reason: str) -> None:
    report["counts"]["error"] += 1
    if len(report["failed"]) < SCAN_REPORT_ITEM_LIMIT:
        report["failed"].append(
            {
                "file_name": file_name,
                "source": source,
                "reason_code": "error",
                "reason": reason,
            }
        )
    if source and source not in report["retryable_files"] and len(report["retryable_files"]) < SCAN_REPORT_ITEM_LIMIT:
        report["retryable_files"].append(source)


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
    pypdf_ok = False
    first_err: Optional[Exception] = None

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
    except PermissionError:
        raise
    except Exception as e:
        pypdfium_ok = False
        first_err = e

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
            pypdf_ok = True
        except PermissionError:
            raise
        except Exception as e:
            if first_err is None:
                first_err = e

    if not pypdfium_ok and not pypdf_ok and first_err is not None:
        raise RuntimeError(f"PDF 损坏或无法读取：{first_err}") from first_err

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


MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024  # 20MB 防 ZIP 炸弹上限


def _safe_read_zip_entry(zf: zipfile.ZipFile, name: str) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > MAX_ZIP_ENTRY_BYTES:
        raise ValueError(f"压缩条目 {name} 解压体积过大（>{MAX_ZIP_ENTRY_BYTES // (1024 * 1024)}MB），已安全中止")
    with zf.open(info, "r") as fp:
        data = fp.read(MAX_ZIP_ENTRY_BYTES + 1)
    if len(data) > MAX_ZIP_ENTRY_BYTES:
        raise ValueError(f"压缩条目 {name} 超过安全读取上限，疑似异常压缩包")
    return data


def _strip_html_tags(raw_html: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw_html or "")
    return re.sub(r"\s+", " ", html_mod.unescape(txt)).strip()


def _extract_xmind(file_path: str) -> ExtractedDocument:
    """解析 XMind (.xmind) 思维导图：同时支持新版 content.json 与老版 XMind 8 content.xml，并防护 ZIP 炸弹。"""
    segments: List[ExtractedSegment] = []

    with zipfile.ZipFile(file_path, "r") as zf:
        names = set(zf.namelist())

        if "content.json" in names:
            raw_bytes = _safe_read_zip_entry(zf, "content.json")
            data = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
            sheets = data if isinstance(data, list) else [data]
            node_budget = [20000]

            def walk_json_topic(topic: Any, path_parts: List[str], out_lines: List[str], depth: int = 0) -> None:
                if not isinstance(topic, dict) or depth > 32 or node_budget[0] <= 0:
                    return
                node_budget[0] -= 1
                title = re.sub(r"\s+", " ", str(topic.get("title") or "")).strip()
                cur_path = path_parts + ([title] if title else [])
                line = " > ".join(cur_path)

                labels = topic.get("labels")
                if isinstance(labels, list):
                    clean_labels = [str(lb).strip() for lb in labels if str(lb).strip()]
                    if clean_labels:
                        line += f" [标签: {', '.join(clean_labels)}]"

                note_text = ""
                notes_obj = topic.get("notes")
                if isinstance(notes_obj, dict):
                    plain = notes_obj.get("plain")
                    if isinstance(plain, dict) and plain.get("content"):
                        note_text = re.sub(r"\s+", " ", str(plain["content"])).strip()
                    elif isinstance(plain, str) and plain.strip():
                        note_text = re.sub(r"\s+", " ", plain).strip()
                    elif isinstance(notes_obj.get("realHTML"), dict) and notes_obj["realHTML"].get("content"):
                        note_text = _strip_html_tags(str(notes_obj["realHTML"]["content"]))
                if note_text:
                    line += f" | 备注: {note_text}"

                if line.strip():
                    out_lines.append(line.strip())

                children = topic.get("children")
                if isinstance(children, dict):
                    for bucket in ("attached", "detached", "summary", "callout"):
                        sub = children.get(bucket)
                        if isinstance(sub, list):
                            for child in sub:
                                walk_json_topic(child, cur_path, out_lines, depth + 1)

            for s_idx, sheet in enumerate(sheets, 1):
                if not isinstance(sheet, dict):
                    continue
                sheet_title = re.sub(r"\s+", " ", str(sheet.get("title") or "")).strip() or f"画布 {s_idx}"
                lines: List[str] = []
                root_topic = sheet.get("rootTopic")
                if isinstance(root_topic, dict):
                    walk_json_topic(root_topic, [], lines, 0)
                if lines:
                    segments.append(ExtractedSegment(location=f"画布: {sheet_title}", text="\n".join(lines)))

            return ExtractedDocument(segments=segments)

        if "content.xml" in names:
            raw_bytes = _safe_read_zip_entry(zf, "content.xml")
            root = ET.fromstring(raw_bytes)
            node_budget = [20000]

            def local_name(tag: str) -> str:
                return tag.rsplit("}", 1)[-1] if "}" in tag else tag

            def direct_child_text(elem: ET.Element, name: str) -> str:
                for ch in elem:
                    if local_name(ch.tag) == name:
                        return re.sub(r"\s+", " ", "".join(ch.itertext())).strip()
                return ""

            def walk_xml_topic(topic_el: ET.Element, path_parts: List[str], out_lines: List[str], depth: int = 0) -> None:
                if depth > 32 or node_budget[0] <= 0:
                    return
                node_budget[0] -= 1
                title = direct_child_text(topic_el, "title")
                cur_path = path_parts + ([title] if title else [])
                line = " > ".join(cur_path)

                labels: List[str] = []
                note_text = ""
                child_topics: List[ET.Element] = []

                for ch in topic_el:
                    ln = local_name(ch.tag)
                    if ln == "labels":
                        for lb in ch:
                            if local_name(lb.tag) == "label":
                                t = re.sub(r"\s+", " ", "".join(lb.itertext())).strip()
                                if t:
                                    labels.append(t)
                    elif ln == "notes":
                        plain = direct_child_text(ch, "plain")
                        if plain:
                            note_text = plain
                        else:
                            html_txt = direct_child_text(ch, "html")
                            if html_txt:
                                note_text = _strip_html_tags(html_txt)
                    elif ln == "children":
                        for topics_wrap in ch:
                            if local_name(topics_wrap.tag) == "topics":
                                for sub_t in topics_wrap:
                                    if local_name(sub_t.tag) == "topic":
                                        child_topics.append(sub_t)

                if labels:
                    line += f" [标签: {', '.join(labels)}]"
                if note_text:
                    line += f" | 备注: {note_text}"
                if line.strip():
                    out_lines.append(line.strip())

                for sub_t in child_topics:
                    walk_xml_topic(sub_t, cur_path, out_lines, depth + 1)

            sheet_idx = 0
            for el in root:
                if local_name(el.tag) != "sheet":
                    continue
                sheet_idx += 1
                sheet_title = direct_child_text(el, "title") or f"画布 {sheet_idx}"
                lines: List[str] = []
                for ch in el:
                    if local_name(ch.tag) == "topic":
                        walk_xml_topic(ch, [], lines, 0)
                if lines:
                    segments.append(ExtractedSegment(location=f"画布: {sheet_title}", text="\n".join(lines)))

            return ExtractedDocument(segments=segments)

    return ExtractedDocument(segments=[], warning="未在 .xmind 压缩包中发现 content.json 或 content.xml")


def _extract_pptx(file_path: str) -> ExtractedDocument:
    """解析 PowerPoint (.pptx)：提取每页文本框、分组图形、表格及演讲者备注，保留幻灯片页码。"""
    from pptx import Presentation

    prs = Presentation(file_path)
    segments: List[ExtractedSegment] = []

    def collect_shapes(shapes, out_lines: List[str], depth: int = 0) -> None:
        if depth > 8:
            return
        for shape in shapes:
            if getattr(shape, "has_text_frame", False):
                for p in shape.text_frame.paragraphs:
                    txt = p.text.strip()
                    if txt:
                        out_lines.append(txt)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [re.sub(r"\s+", " ", c.text.strip()) for c in row.cells]
                    if any(cells):
                        out_lines.append(" | ".join(cells))
            if hasattr(shape, "shapes"):
                try:
                    collect_shapes(shape.shapes, out_lines, depth + 1)
                except Exception:
                    pass

    for s_idx, slide in enumerate(prs.slides, 1):
        lines: List[str] = []
        collect_shapes(slide.shapes, lines)
        if getattr(slide, "has_notes_slide", False):
            try:
                notes_tf = slide.notes_slide.notes_text_frame
                if notes_tf and notes_tf.text and notes_tf.text.strip():
                    note_clean = re.sub(r"\s+", " ", notes_tf.text.strip())
                    lines.append(f"[演讲者备注] {note_clean}")
            except Exception:
                pass
        if lines:
            segments.append(ExtractedSegment(location=f"第 {s_idx} 页幻灯片", text="\n".join(lines)))

    return ExtractedDocument(segments=segments, page_count=len(prs.slides))


class _CleanHTMLTextParser(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}
    BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "blockquote", "pre", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: List[str] = []
        self.chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if t == "title":
            self._in_title = True
        if self._skip_depth == 0 and t in self.BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t == "title":
            self._in_title = False
        if self._skip_depth == 0 and t in self.BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if data:
            self.chunks.append(data)


def _extract_html(file_path: str) -> ExtractedDocument:
    """解析 HTML / HTM：剔除 <script>/<style> 等噪音标签，提取网页标题与干净正文。"""
    raw = _read_text_auto(file_path)
    parser = _CleanHTMLTextParser()
    parser.feed(raw)
    parser.close()

    title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()[:80]
    body_raw = "".join(parser.chunks)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in body_raw.splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines and title:
        lines = [title]
    if not lines:
        return ExtractedDocument(segments=[])

    loc = f"网页: {title}" if title else "HTML 网页"
    full_text = (f"{title}\n" if title else "") + "\n".join(lines)
    return ExtractedDocument(segments=[ExtractedSegment(location=loc, text=full_text.strip())])


def _extract_json(file_path: str) -> ExtractedDocument:
    """解析结构化 JSON 文档，展开为易检索的键值对路径文本。"""
    raw = _read_text_auto(file_path).strip()
    if not raw:
        return ExtractedDocument(segments=[])
    try:
        parsed = json.loads(raw)
    except Exception:
        return ExtractedDocument(segments=[ExtractedSegment(location="JSON 原文", text=raw)])

    lines: List[str] = []
    limit = [8000]

    def flatten(obj: Any, prefix: str = "", depth: int = 0) -> None:
        if depth > 24 or limit[0] <= 0:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                key_str = f"{prefix}.{k}" if prefix else str(k)
                flatten(v, key_str, depth + 1)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                item_prefix = f"{prefix}[{idx}]" if prefix else f"[{idx}]"
                flatten(item, item_prefix, depth + 1)
        else:
            val_str = "" if obj is None else str(obj).strip()
            if val_str:
                limit[0] -= 1
                lines.append(f"{prefix}: {val_str}" if prefix else val_str)

    flatten(parsed)
    text = "\n".join(lines).strip() if lines else raw
    return ExtractedDocument(segments=[ExtractedSegment(location="JSON 结构文档", text=text)])


def extract_document(file_path: str) -> ExtractedDocument:
    """提取任意受支持文档的结构化分段与位置元数据。"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == ".pdf":
            return _extract_pdf(file_path)
        if ext == ".docx":
            return _extract_docx(file_path)
        if ext == ".pptx":
            return _extract_pptx(file_path)
        if ext == ".xlsx":
            return _extract_xlsx(file_path)
        if ext == ".xls":
            return _extract_xls(file_path)
        if ext == ".xmind":
            return _extract_xmind(file_path)
        if ext in {".html", ".htm"}:
            return _extract_html(file_path)
        if ext == ".json":
            return _extract_json(file_path)
        if ext == ".md":
            return _extract_markdown(file_path)
        if ext == ".csv":
            return _extract_csv(file_path)
        if ext in {".txt", ".jsonl", ".yaml"}:
            text = _read_text_auto(file_path).strip()
            return ExtractedDocument(segments=[ExtractedSegment(location="全文", text=text)] if text else [])
    except PermissionError as e:
        err_msg = f"权限不足，无法读取：{e}"
        return ExtractedDocument(segments=[], warning=err_msg, error=err_msg)
    except Exception as e:
        err_msg = f"解析失败（文件可能已损坏）：{e}"
        return ExtractedDocument(segments=[], warning=err_msg, error=err_msg)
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
            if is_hash_or_uuid_noise(p):
                continue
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
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-32000;")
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


MAX_JSON_CHUNKS = 50000


def _sync_documents_json_from_sqlite(conn: sqlite3.Connection, docs_file: Path, max_json_chunks: int = MAX_JSON_CHUNKS) -> List[Dict[str, Any]]:
    total_chunks = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
    if total_chunks > max_json_chunks:
        # 超大规模索引（> 5万切片）直接以 SQLite 为唯一主库，避免写出数百 MB 的冗余 JSON 镜像拖慢启动与内存
        return []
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
    if all_docs:
        _atomic_write_json(docs_file, all_docs)
    return all_docs


def build_index(
    callback: Optional[Callable[[str, int, str, Optional[Dict[str, Any]]], None]] = None,
    enable_vector: Optional[bool] = None,
    cancel_event: Optional[threading.Event] = None,
    retry_files: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """执行增量文档扫描、SQLite FTS5 建库与可选本地向量化建库。

    支持：
    - 自定义排除规则（[EXCLUDE_RULES] exclude_dirs / exclude_keywords）；
    - os.walk(..., followlinks=False) 防止符号链接死循环；
    - cancel_event 取消信号：在目录扫描、逐文件解析与向量批次前安全中止，不损坏已有 SQLite 索引；
    - retry_files：仅重试指定失败文件，不误删其他已有索引；
    - 结构化 scan_report（过大跳过 / 扫描版 PDF / 敏感词过滤 / 排除目录 / 权限或损坏失败 / 可重试列表）。
    """
    t_start = time.perf_counter()
    scan_report = _make_empty_scan_report()

    def is_cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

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
    exclude_rules = config_io.get_exclude_rules(cfg_file)
    custom_exclude_dirs = exclude_rules["exclude_dirs"]
    custom_exclude_keywords = [k.lower() for k in exclude_rules["exclude_keywords"]]
    builtin_sensitive_lower = [k.lower() for k in SENSITIVE_NAME_KEYWORDS]
    enabled_extensions = set(config_io.get_enabled_extensions(cfg_file))

    is_retry_mode = bool(retry_files)
    sources: List[str] = []
    if cfg.has_section("KNOWLEDGE_SOURCES"):
        for _, v in cfg.items("KNOWLEDGE_SOURCES"):
            v = (v or "").strip()
            if v and os.path.exists(v):
                sources.append(v)

    if not sources and not is_retry_mode:
        err = "还没有可用的知识目录。请先在左侧选择本地文件夹、使用常用区向导或拖拽上传文件，再点击【扫描入库】。"
        emit("error", 0, err, {"scan_report": scan_report})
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

    if is_cancelled():
        scan_report["cancelled"] = True
        msg = "扫描已安全取消（尚未修改已有本地索引）。"
        emit("cancelled", 5, msg, {"cancelled": True, "processed": 0, "total": 0, "scan_report": scan_report})
        return False, msg

    if is_retry_mode:
        emit("scanning", 12, f"正在准备重试 {len(retry_files or [])} 份失败文档...")
    else:
        emit("scanning", 12, f"发现 {len(sources)} 个有效知识目录，正在安全扫描文档变化（不跟随符号链接）...")

    candidate_files: List[Dict[str, Any]] = []
    seen_keys = set()

    def _inspect_and_add_file(fp: str, file_name: str, folder_name: str) -> None:
        ext = os.path.splitext(file_name)[1].lower()
        if ext not in enabled_extensions:
            return
        try:
            if os.path.islink(fp):
                _record_skip(scan_report, "symlink_skipped", file_name, fp, "跳过符号链接文件（防循环与越界读取）")
                return
            st = os.stat(fp)
        except PermissionError as e:
            _record_failure(scan_report, file_name, fp, f"权限不足，无法访问文件：{e}")
            return
        except OSError as e:
            _record_failure(scan_report, file_name, fp, f"文件无法读取或已损坏：{e}")
            return

        if st.st_size < 1:
            _record_skip(scan_report, "empty", file_name, fp, "空文件（0 字节），已跳过")
            return
        if st.st_size > max_file_size:
            mb = round(st.st_size / (1024 * 1024), 1)
            lim_mb = round(max_file_size / (1024 * 1024), 1)
            _record_skip(
                scan_report,
                "too_large",
                file_name,
                fp,
                f"文件过大（{mb} MB > 上限 {lim_mb} MB），已自动跳过",
            )
            return

        fn_low = file_name.lower()
        hit_builtin = next((k for k in builtin_sensitive_lower if k in fn_low), None)
        if hit_builtin is not None:
            _record_skip(
                scan_report,
                "privacy_filtered",
                file_name,
                fp,
                f"命中内置隐私文件名黑名单（{hit_builtin}），已自动跳过",
            )
            return
        hit_custom = next((k for k in custom_exclude_keywords if k in fn_low), None)
        if hit_custom is not None:
            _record_skip(
                scan_report,
                "privacy_filtered",
                file_name,
                fp,
                f"命中自定义排除关键词（{hit_custom}），已跳过",
            )
            return

        key = os.path.normcase(fp)
        if key in seen_keys:
            return
        seen_keys.add(key)
        candidate_files.append(
            {
                "path": fp,
                "name": file_name,
                "ext": ext.lstrip("."),
                "folder": folder_name or "知识库",
                "mtime": float(st.st_mtime),
                "size": int(st.st_size),
            }
        )

    if is_retry_mode:
        for raw_fp in retry_files or []:
            if is_cancelled():
                scan_report["cancelled"] = True
                msg = "失败文件重试已安全取消（已有索引未受损）。"
                emit("cancelled", 15, msg, {"cancelled": True, "processed": 0, "total": 0, "scan_report": scan_report})
                return False, msg
            fp = os.path.abspath(str(raw_fp))
            _inspect_and_add_file(fp, os.path.basename(fp), os.path.basename(os.path.dirname(fp)) or "知识库")
    else:
        walk_errors: List[Tuple[str, str]] = []
        visited_dirs = 0
        last_heartbeat = time.perf_counter()

        def _on_walk_error(err: OSError) -> None:
            bad_p = getattr(err, "filename", "") or ""
            walk_errors.append((bad_p, str(err)))

        total_sources = max(1, len(sources))
        for s_idx, s_path in enumerate(sources, 1):
            if is_cancelled():
                scan_report["cancelled"] = True
                msg = "目录遍历阶段已安全取消（已有本地索引保持完整未受损）。"
                emit("cancelled", 15, msg, {"cancelled": True, "processed": 0, "total": 0, "scan_report": scan_report})
                return False, msg

            abs_source = os.path.abspath(s_path)
            src_label = os.path.basename(abs_source.rstrip("/\\")) or abs_source
            src_pct = 12 + int(((s_idx - 1) / total_sources) * 9)
            emit(
                "scanning",
                src_pct,
                f"正在扫描目录 [{s_idx}/{total_sources}] {src_label}（已遍历 {visited_dirs} 个子目录，发现 {len(candidate_files)} 份文档）...",
                {"visited_dirs": visited_dirs, "files_count": len(candidate_files), "current_dir": abs_source},
            )
            last_heartbeat = time.perf_counter()

            for root, dirs, files in os.walk(abs_source, followlinks=False, onerror=_on_walk_error):
                visited_dirs += 1
                if is_cancelled():
                    scan_report["cancelled"] = True
                    msg = "目录遍历阶段已安全取消（已有本地索引保持完整未受损）。"
                    emit("cancelled", 18, msg, {"cancelled": True, "processed": 0, "total": 0, "scan_report": scan_report})
                    return False, msg

                now_hb = time.perf_counter()
                if now_hb - last_heartbeat >= 0.6:
                    last_heartbeat = now_hb
                    cur_label = os.path.basename(root.rstrip("/\\")) or root
                    hb_pct = min(21, 12 + int(((s_idx - 0.5) / total_sources) * 9))
                    emit(
                        "scanning",
                        hb_pct,
                        f"正在扫描 [{s_idx}/{total_sources}] {src_label} / {cur_label} · 已遍历 {visited_dirs} 个目录，发现 {len(candidate_files)} 份文档...",
                        {"visited_dirs": visited_dirs, "files_count": len(candidate_files), "current_dir": root},
                    )

                kept_dirs: List[str] = []
                for d in dirs:
                    full_d = os.path.join(root, d)
                    skip_dir, reason = _should_exclude_dir(d, full_d, abs_source, custom_exclude_dirs)
                    if skip_dir:
                        if reason == "symlink":
                            _record_skip(scan_report, "symlink_skipped", d, full_d, "跳过符号链接目录（防死循环）")
                        elif reason.startswith("custom:"):
                            rule_txt = reason.split(":", 1)[1]
                            _record_skip(
                                scan_report,
                                "excluded_dirs",
                                d,
                                full_d,
                                f"命中自定义排除目录规则（{rule_txt}），已跳过",
                            )
                        else:
                            scan_report["counts"]["excluded_dirs"] += 1
                    else:
                        kept_dirs.append(d)
                dirs[:] = kept_dirs

                folder_name = os.path.basename(root) or "知识库"
                for f_idx, f in enumerate(files):
                    if f_idx % 50 == 0 and is_cancelled():
                        scan_report["cancelled"] = True
                        msg = "目录遍历阶段已安全取消（已有本地索引保持完整未受损）。"
                        emit("cancelled", 18, msg, {"cancelled": True, "processed": 0, "total": 0, "scan_report": scan_report})
                        return False, msg
                    fp = os.path.abspath(os.path.join(root, f))
                    _inspect_and_add_file(fp, f, folder_name)

        for bad_p, err_s in walk_errors:
            _record_failure(scan_report, os.path.basename(bad_p) or bad_p or "目录", bad_p, f"目录权限不足或无法访问：{err_s}")

    scan_report["discovered_files"] = len(candidate_files)
    emit(
        "scanning",
        22,
        f"扫描完成，发现 {len(candidate_files)} 份受支持文档，正在比对增量指纹...",
        {"files_count": len(candidate_files), "scan_report": scan_report},
    )
    if not candidate_files:
        ext_display = " / ".join(e.lstrip(".").upper() for e in sorted(enabled_extensions))
        err = f"未在已关联目录中发现可解析知识文档（当前已启用格式：{ext_display}）。"
        emit("error", 22, err, {"scan_report": scan_report})
        return False, err

    conn = init_sqlite_db(db_file)
    warnings: List[Dict[str, str]] = []
    reused_files = 0
    parsed_files = 0
    removed_files = 0
    processed_count = 0
    cancelled_mid_run = False

    try:
        existing_rows = {
            row["file_path"]: dict(row)
            for row in conn.execute(
                "SELECT file_path, mtime, size, sha256, chunk_count, status, warning FROM files"
            ).fetchall()
        }

        if not is_retry_mode and not is_cancelled():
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
            if is_cancelled():
                cancelled_mid_run = True
                break

            fp = item["path"]
            prev = existing_rows.get(fp)
            unchanged = False
            file_hash = ""

            if prev is not None and not is_retry_mode and prev.get("status") != "error":
                # 快速命中：mtime + size 完全未变则跳过哈希和解析
                if abs(float(prev["mtime"]) - item["mtime"]) < 1e-6 and int(prev["size"]) == item["size"]:
                    unchanged = True
                    file_hash = prev["sha256"]
                else:
                    try:
                        file_hash = compute_sha256(fp)
                    except OSError as e:
                        _record_failure(scan_report, item["name"], fp, f"读取校验失败（可能权限不足）：{e}")
                        processed_count = idx
                        continue
                    if file_hash == prev["sha256"]:
                        unchanged = True
                        with conn:
                            conn.execute(
                                "UPDATE files SET mtime = ?, size = ?, updated_at = ? WHERE file_path = ?",
                                (item["mtime"], item["size"], time.time(), fp),
                            )

            if unchanged:
                reused_files += 1
                if prev and prev.get("status") == "scanned_pdf":
                    w_txt = prev.get("warning") or "疑似扫描版无文本 PDF"
                    warnings.append({"file_name": item["name"], "source": fp, "warning": w_txt})
                    _record_skip(scan_report, "scanned_pdf", item["name"], fp, w_txt)
                elif prev and prev.get("warning"):
                    warnings.append({"file_name": item["name"], "source": fp, "warning": prev["warning"]})
            else:
                if not file_hash:
                    try:
                        file_hash = compute_sha256(fp)
                    except OSError as e:
                        _record_failure(scan_report, item["name"], fp, f"读取失败（权限不足或文件不可读）：{e}")
                        processed_count = idx
                        continue
                extracted = extract_document(fp)
                parsed_files += 1
                chunk_pairs = chunk_segments(
                    extracted.segments,
                    chunk_size=chunk_size,
                    overlap=chunk_overlap,
                    max_chunks_per_file=max_chunks_per_file,
                )
                if extracted.error:
                    status = "error"
                    _record_failure(scan_report, item["name"], fp, extracted.error)
                elif extracted.is_scanned_pdf:
                    status = "scanned_pdf"
                    _record_skip(
                        scan_report,
                        "scanned_pdf",
                        item["name"],
                        fp,
                        extracted.warning or "疑似扫描版无文本 PDF，需 OCR 后再入库",
                    )
                elif chunk_pairs:
                    status = "indexed"
                else:
                    status = "empty"
                    _record_skip(scan_report, "empty", item["name"], fp, "未提取到有效文本内容")

                warn_msg = extracted.warning or extracted.error or ""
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

            processed_count = idx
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

        # 读取当前已提交的全量切片（无论完成还是取消，均保证 SQLite 与 documents.json 一致无损坏）
        all_docs = _sync_documents_json_from_sqlite(conn, docs_file)
        total_chunks_count = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        indexed_files_total = int(conn.execute("SELECT COUNT(*) FROM files WHERE chunk_count > 0").fetchone()[0])
    finally:
        conn.close()

    scan_report["processed_files"] = processed_count
    scan_report["indexed_files"] = indexed_files_total
    scan_report["parsed_files"] = parsed_files
    scan_report["reused_files"] = reused_files
    scan_report["removed_files"] = removed_files

    if cancelled_mid_run:
        scan_report["cancelled"] = True
        elapsed_ms = round((time.perf_counter() - t_start) * 1000, 1)
        pct = 25 + int((processed_count / max(1, len(candidate_files))) * 40)
        msg = (
            f"扫描已安全取消（已处理 {processed_count}/{len(candidate_files)} 份，"
            f"当前保留 {total_chunks_count} 条有效检索切片，已有索引保持完整未受损）。"
        )
        emit(
            "cancelled",
            pct,
            msg,
            {
                "cancelled": True,
                "processed": processed_count,
                "total": len(candidate_files),
                "files": indexed_files_total,
                "chunks": total_chunks_count,
                "parsed_files": parsed_files,
                "reused_files": reused_files,
                "removed_files": removed_files,
                "warnings": warnings,
                "scan_report": scan_report,
                "elapsed_ms": elapsed_ms,
            },
        )
        return False, msg

    if not total_chunks_count:
        if warnings:
            first_w = warnings[0]["warning"]
            err = f"未提取到可检索文本切片。提示：{first_w}"
        else:
            err = "未提取到有效文本内容，请检查文档是否为空或纯图片扫描件。"
        emit("error", 65, err, {"warnings": warnings, "scan_report": scan_report})
        return False, err

    emit("saving", 70, f"SQLite FTS5 全文索引已就绪（共 {total_chunks_count} 条切片），正在汇总结果...")

    # 可选向量建库（若本地向量模型可用或允许下载，则增量计算；支持取消信号，失败也不阻断本地直搜）
    vector_ready = False
    matrix_shape = [0, 0]
    if want_vector and all_docs:
        try:
            from vector_engine import is_local_embed_model_cached, load_embed_model

            can_load = is_local_embed_model_cached() or (not strict_offline)
            if can_load:
                if is_cancelled():
                    scan_report["cancelled"] = True
                    msg = f"扫描已在向量化前安全取消（已保留 {len(all_docs)} 条 SQLite 全文索引切片）。"
                    emit(
                        "cancelled",
                        72,
                        msg,
                        {
                            "cancelled": True,
                            "processed": processed_count,
                            "total": len(candidate_files),
                            "files": indexed_files_total,
                            "chunks": total_chunks_count,
                            "scan_report": scan_report,
                        },
                    )
                    return False, msg

                emit("embedding", 75, "正在检查本地向量引擎 (BAAI/bge-small-zh-v1.5)...")
                embed_model = load_embed_model(allow_download=not strict_offline)
                texts = [d["content"] for d in all_docs]
                vectors_list: List[Any] = []
                batch_size = 128
                total_batches = max(1, (len(texts) + batch_size - 1) // batch_size)
                for b_idx, start_i in enumerate(range(0, len(texts), batch_size), 1):
                    if is_cancelled():
                        scan_report["cancelled"] = True
                        msg = f"扫描已在向量化阶段安全取消（已保留 {len(all_docs)} 条 SQLite 全文索引切片，索引完整可用）。"
                        emit(
                            "cancelled",
                            75 + int(((b_idx - 1) / total_batches) * 20),
                            msg,
                            {
                                "cancelled": True,
                                "processed": processed_count,
                                "total": len(candidate_files),
                                "files": indexed_files_total,
                                "chunks": total_chunks_count,
                                "scan_report": scan_report,
                            },
                        )
                        return False, msg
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
    issue_parts = []
    if scan_report["counts"]["scanned_pdf"]:
        issue_parts.append(f"扫描版 PDF {scan_report['counts']['scanned_pdf']} 份")
    if scan_report["counts"]["too_large"]:
        issue_parts.append(f"过大跳过 {scan_report['counts']['too_large']} 份")
    if scan_report["counts"]["privacy_filtered"]:
        issue_parts.append(f"敏感词过滤 {scan_report['counts']['privacy_filtered']} 份")
    if scan_report["counts"]["error"]:
        issue_parts.append(f"读取失败 {scan_report['counts']['error']} 份")
    warn_suffix = f"（{'，'.join(issue_parts)}）" if issue_parts else ""
    msg = (
        f"建库完成（{mode_desc}，耗时 {elapsed_ms} ms）：共 {len(candidate_files)} 份文档、"
        f"{total_chunks_count} 条切片（新解析 {parsed_files}、复用 {reused_files}、清理 {removed_files}）{warn_suffix}。"
    )
    emit(
        "done",
        100,
        msg,
        {
            "files": len(candidate_files),
            "chunks": total_chunks_count,
            "parsed_files": parsed_files,
            "reused_files": reused_files,
            "removed_files": removed_files,
            "vector_ready": vector_ready,
            "matrix": matrix_shape,
            "warnings": warnings,
            "scan_report": scan_report,
            "elapsed_ms": elapsed_ms,
        },
    )
    return True, msg


def prune_disabled_formats(
    db_path: Optional[Path] = None,
    cfg_path: Optional[Path] = None,
    keep_extensions: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """一键从 SQLite brain.db 安全清理当前未启用的非知识格式（如历史扫入的 .json/.yaml/.jsonl）。

    完整保留所有已启用的知识文档（PDF / DOCX / PPTX / XLSX / XLS / CSV / XMind / MD / HTML / TXT）索引，
    无需重扫目录即可立竿见影净化搜索与目录树。
    """
    cfg_file = Path(cfg_path) if cfg_path is not None else ensure_config_exists()
    db_file = Path(db_path) if db_path is not None else get_db_file()
    docs_file = get_docs_file()
    vectors_file = get_vectors_file()

    if keep_extensions is not None:
        keep_with_dot = config_io.normalize_extension_list(keep_extensions)
        if not keep_with_dot:
            keep_with_dot = sorted(DEFAULT_KNOWLEDGE_EXTENSIONS)
    else:
        keep_with_dot = config_io.get_enabled_extensions(cfg_file)

    keep_bare = sorted({e.lstrip(".").lower() for e in keep_with_dot if e})
    if not db_file.exists():
        return {
            "status": "ok",
            "removed_files": 0,
            "removed_chunks": 0,
            "removed_by_ext": {},
            "remaining_files": 0,
            "remaining_chunks": 0,
            "kept_extensions": keep_with_dot,
            "message": "当前尚未建立本地索引库，无需清理。",
        }

    placeholders = ",".join("?" for _ in keep_bare)
    removed_by_ext: Dict[str, int] = {}
    removed_files = 0
    removed_chunks = 0
    remaining_files = 0
    remaining_chunks = 0
    fts_optimized = False

    conn = sqlite3.connect(str(db_file), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-32000;")
        stat_rows = conn.execute(
            f"""
            SELECT ltrim(lower(COALESCE(NULLIF(ext, ''), 'txt')), '.') AS ext_norm,
                   COUNT(*) AS file_cnt,
                   COALESCE(SUM(chunk_count), 0) AS chunk_cnt
            FROM files
            WHERE ltrim(lower(COALESCE(NULLIF(ext, ''), 'txt')), '.') NOT IN ({placeholders})
            GROUP BY ext_norm
            """,
            keep_bare,
        ).fetchall()
        for r in stat_rows:
            fc = int(r["file_cnt"])
            removed_by_ext[str(r["ext_norm"])] = fc
            removed_files += fc
            removed_chunks += int(r["chunk_cnt"])

        if removed_files > 0:
            with conn:
                conn.execute(
                    f"""
                    DELETE FROM chunks_fts
                    WHERE rowid IN (
                        SELECT c.id FROM chunks c
                        JOIN files f ON c.file_path = f.file_path
                        WHERE ltrim(lower(COALESCE(NULLIF(f.ext, ''), 'txt')), '.') NOT IN ({placeholders})
                    )
                    """,
                    keep_bare,
                )
                cur_c = conn.execute(
                    f"""
                    DELETE FROM chunks
                    WHERE file_path IN (
                        SELECT file_path FROM files
                        WHERE ltrim(lower(COALESCE(NULLIF(ext, ''), 'txt')), '.') NOT IN ({placeholders})
                    )
                    """,
                    keep_bare,
                )
                if cur_c.rowcount is not None and cur_c.rowcount >= 0:
                    removed_chunks = max(removed_chunks, int(cur_c.rowcount))
                conn.execute(
                    f"""
                    DELETE FROM files
                    WHERE ltrim(lower(COALESCE(NULLIF(ext, ''), 'txt')), '.') NOT IN ({placeholders})
                    """,
                    keep_bare,
                )

            # 合并 FTS5 倒排段，大幅压缩碎片并让清理后的百万级直搜速度翻倍
            try:
                conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize');")
                conn.commit()
                fts_optimized = True
            except Exception:
                fts_optimized = False

            # 同步清理 documents.json 与可能失配的 vectors.npy
            rem_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(chunk_count), 0) AS chunks FROM files"
            ).fetchone()
            remaining_files = int(rem_row["cnt"]) if rem_row else 0
            remaining_chunks = int(rem_row["chunks"]) if rem_row else 0

            if docs_file.exists():
                if remaining_chunks == 0:
                    try:
                        docs_file.unlink()
                    except OSError:
                        pass
                elif remaining_chunks <= MAX_JSON_CHUNKS:
                    _sync_documents_json_from_sqlite(conn, docs_file)
                else:
                    try:
                        docs_file.unlink()
                    except OSError:
                        pass
            if vectors_file.exists():
                try:
                    vectors_file.unlink()
                except OSError:
                    pass
        else:
            rem_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(chunk_count), 0) AS chunks FROM files"
            ).fetchone()
            remaining_files = int(rem_row["cnt"]) if rem_row else 0
            remaining_chunks = int(rem_row["chunks"]) if rem_row else 0
    finally:
        conn.close()

    if removed_files > 0:
        ext_detail = "、".join(f".{k}({v}份)" for k, v in sorted(removed_by_ext.items()))
        msg = (
            f"已安全清理 {removed_files} 份非知识格式文件（{ext_detail}，共 {removed_chunks} 条切片），"
            f"完整保留 {remaining_files} 份知识文档与全部便签数据。"
        )
    else:
        msg = f"索引库非常干净，未发现需清理的非知识格式文件（当前共 {remaining_files} 份知识文档）。"

    return {
        "status": "ok",
        "removed_files": removed_files,
        "removed_chunks": removed_chunks,
        "removed_by_ext": removed_by_ext,
        "remaining_files": remaining_files,
        "remaining_chunks": remaining_chunks,
        "kept_extensions": keep_with_dot,
        "fts_optimized": fts_optimized,
        "message": msg,
    }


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
