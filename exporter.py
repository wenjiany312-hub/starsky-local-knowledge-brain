"""多格式导出引擎：支持 Markdown (.md)、离线 HTML (.html，含 @media print 打印样式)、CSV (.csv) 与 Excel (.xlsx)。"""
from __future__ import annotations

import csv
import html
import io
import re
import time
from typing import Any, Dict, List, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill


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
    items = _normalize_items(payload)
    exported_at = time.strftime("%Y-%m-%d %H:%M:%S")

    lines: List[str] = [
        f"# {title}",
        "",
        f"> 导出时间：{exported_at}  |  导出类型：{kind}",
        "",
    ]

    if query:
        lines.extend([f"## 检索词 / 提问", "", query, ""])

    if answer:
        lines.extend(["## AI 整理结果", "", answer, ""])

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
        blocks.append(
            f'<section class="card"><h2>AI 整理正文</h2><div class="answer-body">{ans_html}</div></section>'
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
    --bg: #faf9f6;
    --surface: #ffffff;
    --border: #e5e2dc;
    --ink: #1c1b19;
    --muted: #65615a;
    --accent: #2f5bea;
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
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(TABLE_HEADERS)
    for row in _build_table_rows(payload):
        writer.writerow(row)
    # UTF-8 BOM 确保 Windows Excel 双击打开中文不乱码
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    filename = f"{_safe_export_stem(title)}.csv"
    return filename, data


def export_xlsx(payload: Dict[str, Any]) -> Tuple[str, bytes]:
    title = str(payload.get("title") or "starsky_table").strip()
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

    bio = io.BytesIO()
    wb.save(bio)
    wb.close()
    filename = f"{_safe_export_stem(title)}.xlsx"
    return filename, bio.getvalue()
