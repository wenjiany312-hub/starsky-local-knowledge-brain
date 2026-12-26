"""多格式导出引擎：支持 Markdown (.md)、离线 HTML (.html，含 @media print 打印样式)、CSV (.csv) 与 Excel (.xlsx)。"""
from __future__ import annotations

import base64
import csv
import html
import io
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

import security_utils


def _safe_export_stem(title: str, default_stem: str = "starsky_export") -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", (title or "").strip()).strip("_.")
    if not stem:
        stem = default_stem
    return stem[:60]


def _normalize_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """从统一导出载荷中提取结构化条目（兼容 search_results / notes / qa citations）。"""
    items = payload.get("items")
    if isinstance(items, list) and items:
        return [x for x in items if isinstance(x, dict)]
    citations = payload.get("citations")
    if isinstance(citations, list) and citations:
        return [x for x in citations if isinstance(x, dict)]
    return []


def export_markdown(payload: Dict[str, Any]) -> Tuple[str, bytes]:
    kind = str(payload.get("kind") or "search")
    title = str(payload.get("title") or "星空本地知识大脑导出").strip()
    query = str(payload.get("query") or "").strip()
    answer = str(payload.get("answer") or "").strip()
    thinking = str(payload.get("thinking") or "").strip()
    edited = bool(payload.get("edited", False))
    items = _normalize_items(payload)
    exported_at = time.strftime("%Y-%m-%d %H:%M:%S")

    edit_tag = "  |  状态：已人工核对编辑" if edited else ""
    lines: List[str] = [
        f"# {title}",
        "",
        f"> 导出时间：{exported_at}  |  导出类型：{kind}{edit_tag}",
        "",
    ]

    if query:
        lines.extend([f"## 检索词 / 提问", "", query, ""])

    if answer:
        ans_heading = "## AI 整理结果（已人工核对编辑）" if edited else "## AI 整理结果"
        lines.extend([ans_heading, "", answer, ""])

    if thinking:
        lines.extend(["<details>", "<summary>思考过程</summary>", "", thinking, "", "</details>", ""])

    if items:
        section_title = "便签贴合集" if kind == "notes" else "引用出处与命中片段"
        lines.extend([f"## {section_title}", ""])
        for idx, it in enumerate(items, 1):
            fn = it.get("file_name") or it.get("title") or f"条目 {idx}"
            cat = it.get("category") or it.get("tag") or ""
            loc = it.get("location") or ""
            src = it.get("source") or ""
            score = it.get("score")
            content = (it.get("content") or it.get("snippet") or "").strip()

            meta_bits = []
            if cat:
                meta_bits.append(f"目录/标签：`{cat}`")
            if loc:
                meta_bits.append(f"位置：`{loc}`")
            if score is not None and score != "":
                meta_bits.append(f"相关度：`{score}`")
            meta_line = " · ".join(meta_bits)

            lines.append(f"### [{idx}] {fn}")
            if meta_line:
                lines.append(f"- {meta_line}")
            if src:
                lines.append(f"- 本地路径：`{src}`")
            lines.append("")
            if content:
                lines.append(content)
                lines.append("")

    md_text = "\n".join(lines).strip() + "\n"
    filename = f"{_safe_export_stem(title)}.md"
    return filename, md_text.encode("utf-8")


def export_html(payload: Dict[str, Any]) -> Tuple[str, bytes]:
    kind = str(payload.get("kind") or "search")
    title = str(payload.get("title") or "星空本地知识大脑导出").strip()
    query = str(payload.get("query") or "").strip()
    answer = str(payload.get("answer") or "").strip()
    edited = bool(payload.get("edited", False))
    items = _normalize_items(payload)
    exported_at = time.strftime("%Y-%m-%d %H:%M:%S")

    esc = html.escape

    blocks: List[str] = []
    if query:
        blocks.append(
            f'<section class="card"><h2>检索词 / 提问</h2><p class="query-text">{esc(query)}</p></section>'
        )
    if answer:
        ans_html = esc(answer).replace("\n", "<br>")
        ans_title = "AI 整理正文（已人工核对编辑）" if edited else "AI 整理正文"
        blocks.append(
            f'<section class="card"><h2>{ans_title}</h2><div class="answer-body">{ans_html}</div></section>'
        )

    if items:
        sec_label = "便签贴合集" if kind == "notes" else "引用出处与原文片段"
        item_cards: List[str] = []
        for idx, it in enumerate(items, 1):
            fn = esc(str(it.get("file_name") or it.get("title") or f"条目 {idx}"))
            cat = esc(str(it.get("category") or it.get("tag") or ""))
            loc = esc(str(it.get("location") or ""))
            src = esc(str(it.get("source") or ""))
            score = it.get("score")
            body = esc(str(it.get("content") or it.get("snippet") or "").strip()).replace("\n", "<br>")

            badges = []
            if cat:
                badges.append(f'<span class="badge">{cat}</span>')
            if loc:
                badges.append(f'<span class="badge badge-loc">{loc}</span>')
            if score is not None and score != "":
                badges.append(f'<span class="badge badge-score">相关度 {esc(str(score))}</span>')

            path_html = f'<div class="src-path">路径：{src}</div>' if src else ""
            item_cards.append(
                f"""
                <article class="cite-card">
                    <div class="cite-head">
                        <span class="cite-idx">[{idx}]</span>
                        <strong class="cite-title">{fn}</strong>
                        <div class="badges">{''.join(badges)}</div>
                    </div>
                    {path_html}
                    <div class="cite-body">{body}</div>
                </article>
                """
            )
        blocks.append(f'<section class="card"><h2>{sec_label}（共 {len(items)} 条）</h2>{"".join(item_cards)}</section>')

    doc_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(title)}</title>
<style>
  :root {{
    --bg: #fbfbf9;
    --surface: #ffffff;
    --border: #eae8e3;
    --ink: #2f2e2b;
    --muted: #6e6b64;
    --accent: #2e64e5;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 32px 20px 56px;
    background: var(--bg);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", sans-serif;
    line-height: 1.72;
  }}
  .wrap {{ max-width: 860px; margin: 0 auto; }}
  header {{
    border-bottom: 1px solid var(--border);
    padding-bottom: 18px;
    margin-bottom: 24px;
  }}
  header h1 {{ margin: 0 0 8px; font-size: 24px; letter-spacing: -0.02em; }}
  .meta {{ color: var(--muted); font-size: 13px; }}
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 20px 24px;
    margin-bottom: 18px;
  }}
  .card h2 {{
    margin: 0 0 14px;
    font-size: 15px;
    color: var(--muted);
    letter-spacing: 0.02em;
    text-transform: uppercase;
  }}
  .query-text {{ font-size: 16px; font-weight: 600; margin: 0; }}
  .answer-body {{ font-size: 15px; }}
  .cite-card {{
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
    margin-bottom: 12px;
    background: #fcfbf9;
    page-break-inside: avoid;
  }}
  .cite-head {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 6px; }}
  .cite-idx {{ color: var(--accent); font-weight: 700; font-size: 13px; }}
  .cite-title {{ font-size: 14px; }}
  .badges {{ display: flex; flex-wrap: wrap; gap: 6px; margin-left: auto; }}
  .badge {{
    font-size: 11px;
    padding: 2px 8px;
    border-radius: 999px;
    background: #efede8;
    color: #4b4842;
  }}
  .badge-loc {{ background: #eef3ff; color: #2447b8; }}
  .badge-score {{ background: #ecf7f0; color: #166534; }}
  .src-path {{ font-size: 11.5px; color: var(--muted); word-break: break-all; margin-bottom: 8px; }}
  .cite-body {{ font-size: 13.5px; color: #2c2a26; }}
  footer {{ text-align: center; color: var(--muted); font-size: 12px; margin-top: 28px; }}
  @media print {{
    body {{ background: #ffffff; padding: 0; }}
    .card {{ border: none; padding: 8px 0; }}
    .cite-card {{ background: #ffffff; border: 1px solid #d4d4d4; }}
    @page {{ margin: 16mm; }}
  }}
</style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>{esc(title)}</h1>
      <div class="meta">星空本地知识大脑 · 离线单文件报告 · 导出时间：{esc(exported_at)}</div>
    </header>
    {''.join(blocks)}
    <footer>本报告由星空本地知识大脑于本机离线生成，所有引用路径均可回溯本机原文件。</footer>
  </div>
</body>
</html>
"""
    filename = f"{_safe_export_stem(title)}.html"
    return filename, doc_html.encode("utf-8")


def _build_table_rows(payload: Dict[str, Any]) -> List[List[Any]]:
    items = _normalize_items(payload)
    rows: List[List[Any]] = []
    if items:
        for idx, it in enumerate(items, 1):
            rows.append(
                [
                    idx,
                    str(it.get("file_name") or it.get("title") or f"条目 {idx}"),
                    str(it.get("category") or it.get("tag") or ""),
                    str(it.get("location") or ""),
                    str(it.get("snippet") or it.get("content") or "").strip(),
                    it.get("score", ""),
                    str(it.get("source") or ""),
                ]
            )
    elif payload.get("answer"):
        rows.append(
            [
                1,
                str(payload.get("title") or "AI 整理结果"),
                "AI 整理",
                "",
                str(payload.get("answer") or "").strip(),
                "",
                "",
            ]
        )
    return rows


TABLE_HEADERS = ["序号", "文件名 / 标题", "目录 / 标签", "位置 / 页码", "匹配摘要 / 内容", "相关度", "原路径"]


def export_csv(payload: Dict[str, Any]) -> Tuple[str, bytes]:
    title = str(payload.get("title") or "starsky_table").strip()
    answer = str(payload.get("answer") or "").strip()
    edited = bool(payload.get("edited", False))
    items = _normalize_items(payload)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(TABLE_HEADERS)
    for row in _build_table_rows(payload):
        writer.writerow(row)
    # 当同时存在 AI 整理正文（含人工编辑）与引用列表时，追加正文行确保表格导出不丢人工修改内容
    if items and answer:
        writer.writerow(
            [
                "正文",
                title,
                "AI 整理正文（已人工核对编辑）" if edited else "AI 整理正文",
                "",
                answer,
                "",
                "",
            ]
        )
    # UTF-8 BOM 确保 Windows Excel 双击打开中文不乱码
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    filename = f"{_safe_export_stem(title)}.csv"
    return filename, data


def export_xlsx(payload: Dict[str, Any]) -> Tuple[str, bytes]:
    title = str(payload.get("title") or "starsky_table").strip()
    query = str(payload.get("query") or "").strip()
    answer = str(payload.get("answer") or "").strip()
    edited = bool(payload.get("edited", False))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "导出结果"

    header_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    header_font = Font(bold=True, color="1E293B", size=11)
    cell_align = Alignment(vertical="top", wrap_text=True)

    ws.append(TABLE_HEADERS)
    for col_idx in range(1, len(TABLE_HEADERS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", horizontal="left")

    for row in _build_table_rows(payload):
        ws.append(row)

    col_widths = [8, 28, 18, 18, 60, 12, 46]
    for col_idx, width in enumerate(col_widths, 1):
        col_letter = openpyxl.utils.get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = width

    for r_idx in range(2, ws.max_row + 1):
        for c_idx in range(1, len(TABLE_HEADERS) + 1):
            ws.cell(row=r_idx, column=c_idx).alignment = cell_align

    ws.freeze_panes = "A2"

    # 若存在 AI 整理正文（含人工编辑版本），单独附带「AI整理正文」工作表，兼顾引用明细与编辑后正文完整保留
    if answer and _normalize_items(payload):
        ws_ans = wb.create_sheet("AI整理正文")
        ws_ans.append(["字段", "内容"])
        for col_idx in (1, 2):
            c = ws_ans.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(vertical="center", horizontal="left")
        ws_ans.append(["报告标题", title])
        if query:
            ws_ans.append(["原始提问", query])
        ws_ans.append(["内容状态", "已人工核对编辑" if edited else "AI 生成"])
        ws_ans.append(["正文内容", answer])
        ws_ans.column_dimensions["A"].width = 16
        ws_ans.column_dimensions["B"].width = 96
        for r_idx in range(2, ws_ans.max_row + 1):
            ws_ans.cell(row=r_idx, column=1).alignment = cell_align
            ws_ans.cell(row=r_idx, column=2).alignment = cell_align
        ws_ans.freeze_panes = "A2"

    bio = io.BytesIO()
    wb.save(bio)
    wb.close()
    filename = f"{_safe_export_stem(title)}.xlsx"
    return filename, bio.getvalue()


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _decode_png_base64(raw_b64: str) -> bytes:
    text = (raw_b64 or "").strip()
    if not text:
        raise ValueError("PNG 图片数据为空")
    if "," in text and text.lower().startswith("data:image/"):
        text = text.split(",", 1)[1].strip()
    try:
        data = base64.b64decode(text, validate=True)
    except Exception as e:
        raise ValueError(f"PNG Base64 解码失败：{e}") from e
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("无效的 PNG 图片内容（文件头校验失败）")
    if len(data) > 40 * 1024 * 1024:
        raise ValueError("PNG 图片体积超过 40 MB 上限")
    return data


def save_export_local(
    payload: Dict[str, Any],
    fmt: str,
    target_dir: str | Path,
    png_base64: Optional[str] = None,
) -> Dict[str, Any]:
    """将导出内容安全保存到用户指定的本机文件夹（防路径穿越、拒写系统目录、同名自动 _2 防覆盖）。"""
    ok, resolved_dir, err = security_utils.validate_export_dir(str(target_dir or ""))
    if not ok or resolved_dir is None:
        raise PermissionError(err)

    norm_fmt = str(fmt or "").strip().lower().lstrip(".")
    if norm_fmt == "markdown":
        norm_fmt = "md"

    title = str((payload or {}).get("title") or "星空本地知识大脑导出").strip()

    if norm_fmt == "md":
        filename, data = export_markdown(payload)
    elif norm_fmt == "html":
        filename, data = export_html(payload)
    elif norm_fmt == "xlsx":
        filename, data = export_xlsx(payload)
    elif norm_fmt == "csv":
        filename, data = export_csv(payload)
    elif norm_fmt == "png":
        data = _decode_png_base64(png_base64 or str((payload or {}).get("png_base64") or ""))
        filename = f"{_safe_export_stem(title, 'starsky_card')}.png"
    else:
        raise ValueError(f"不支持的本机保存格式：{norm_fmt}（仅支持 md / html / xlsx / csv / png）")

    # 再次严格清洗文件名，杜绝任何路径穿越字符
    clean_name = os.path.basename(filename.replace("\\", "/")).strip().lstrip(".")
    stem, ext = os.path.splitext(clean_name)
    safe_filename = f"{_safe_export_stem(stem)}{ext.lower()}"

    resolved_dir.mkdir(parents=True, exist_ok=True)
    dest = security_utils.resolve_unique_upload_path(resolved_dir, safe_filename)

    # 再次确认最终目标路径仍严格位于 resolved_dir 内
    if not dest.resolve().is_relative_to(resolved_dir):
        raise PermissionError("安全拦截：导出文件路径越出目标文件夹")

    fd, tmp_path = tempfile.mkstemp(prefix=".export_", suffix=ext.lower(), dir=str(resolved_dir))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    security_utils.register_export_dir(resolved_dir)
    return {
        "ok": True,
        "saved_path": str(dest),
        "dir_path": str(resolved_dir),
        "filename": dest.name,
        "format": norm_fmt,
        "size": len(data),
    }
