"""多格式导出引擎：支持 Markdown (.md)、离线出版级 HTML (.html，内置 3 套主题 + 完整安全 Markdown 渲染 + 章节目录 + @media print)、CSV (.csv) 与 Excel (.xlsx)。"""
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

    if kind == "conversation":
        for i, turn in enumerate(payload.get("turns") or [], 1):
            edited_label = " · 已人工编辑" if turn.get("edited") else ""
            lines.extend([f"## 第 {i} 轮{edited_label}", "", "### 提问", "", str(turn.get("query") or ""),
                          "", "### 回答", "", str(turn.get("answer") or ""), ""])
            if turn.get("error"):
                lines.extend([f"未完成 · {turn['error']}", ""])
            refs = _normalize_items(turn)
            lines.extend([f"### 本轮来源 · {len(refs)}", ""])
            for n, ref in enumerate(refs, 1):
                name = ref.get("file_name") or ref.get("title") or "来源"
                lines.extend([f"- [{n}] {name} · {ref.get('location') or ''} · {ref.get('source') or ''}",
                              "", str(ref.get("content") or ref.get("snippet") or ""), ""])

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
    if kind in ("conversation", "notes"):
        # Encode raw HTML and neutralize inline/reference links and image syntax.
        md_text = html.escape(md_text, quote=False).replace("[", "&#91;")
    filename = f"{_safe_export_stem(title)}.md"
    return filename, md_text.encode("utf-8")


EXPORT_HTML_THEMES: Dict[str, Dict[str, str]] = {
    "business_tabler": {
        "id": "business_tabler",
        "name": "商业报告版（默认）",
        "description": "Tabler 风格青绿/石板灰高管报告头部、KPI 指标胶囊、吸顶章节目录与 A4 打印优化",
    },
    "notion_paper": {
        "id": "notion_paper",
        "name": "Notion 温润纸白版",
        "description": "温润暖纸 #FBFBF9 底色、细线卡片与舒适长文阅读节奏",
    },
    "print_clean": {
        "id": "print_clean",
        "name": "极简汇报打印版",
        "description": "纯白高对比度零冗余排版，专为打印导出 PDF 与正式汇报优化",
    },
}


def normalize_html_theme(raw_theme: Any) -> str:
    t = str(raw_theme or "business_tabler").strip().lower()
    return t if t in EXPORT_HTML_THEMES else "business_tabler"


def _sanitize_href(raw_url: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f\s]+", "", str(raw_url or ""))
    low = cleaned.lower()
    if low.startswith(("http://", "https://", "mailto:", "#")):
        return str(raw_url).strip()
    return ""


def _render_inline_md(text: str, citations_count: int = 0) -> str:
    """安全渲染行内 Markdown：严格先保护代码并 XSS 转义，再处理加粗/斜体/链接/引用脚标。"""
    if not text:
        return ""

    # 1. 保护行内代码 `...`
    code_tokens: List[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        idx = len(code_tokens)
        code_tokens.append(f"<code>{html.escape(m.group(2), quote=True)}</code>")
        return f"\uE000C{idx}\uE001"

    working = re.sub(r"(`+)([^`\n]+?)\1", _stash_code, text)

    # 2. 保护 Markdown 链接 [label](url)（严格协议白名单）
    link_tokens: List[str] = []

    def _stash_link(m: re.Match[str]) -> str:
        label_raw = m.group(1)
        url_raw = m.group(2)
        safe_url = _sanitize_href(url_raw)
        if not safe_url:
            return label_raw
        idx = len(link_tokens)
        label_html = _render_inline_md(label_raw, citations_count=0)
        link_tokens.append(
            f'<a href="{html.escape(safe_url, quote=True)}" target="_blank" rel="noopener noreferrer">{label_html}</a>'
        )
        return f"\uE000L{idx}\uE001"

    working = re.sub(r"\[([^\]]+?)\]\(([^)\s]+)\)", _stash_link, working)

    # 3. 严格 HTML 转义（彻底杜绝任何 <script> / on* / 原始 HTML 注入）
    working = html.escape(working, quote=True)

    # 4. CJK 安全的加粗/斜体/删除线（支持中文标点、数字、emoji、内部空格与偶发单边未闭合 **）
    working = re.sub(r"\*{4,}(?=[^\s*])", "**", working)
    working = re.sub(r"(?<=[^\s*])\*{4,}", "**", working)
    working = re.sub(
        r"(?<!\*)\*\*\*((?:(?!\*\*\*).)+?)\*\*\*(?!\*)",
        lambda m: f"<strong><em>{m.group(1)}</em></strong>" if m.group(1).strip() else m.group(0),
        working,
    )
    working = re.sub(
        r"(?<!\*)\*\*((?:(?!\*\*).)+?)\*\*(?!\*)",
        lambda m: f"<strong>{m.group(1)}</strong>" if m.group(1).strip() else m.group(0),
        working,
    )
    working = re.sub(
        r"(?<!\*)\*\*((?:(?!\*\*).)+?)\*\*\*",
        lambda m: f"<strong>{m.group(1)}</strong>*" if m.group(1).strip() else m.group(0),
        working,
    )
    # 兜底修复行尾未闭合 **（如 广告前贡献：**12 元 / 单）
    if "**" in working:
        working = re.sub(
            r"([：:]\s*)\*\*([^\n*]{1,80})$",
            lambda m: f"{m.group(1)}<strong>{m.group(2).strip()}</strong>" if m.group(2).strip() else m.group(0),
            working,
        )
        if working.count("**") == 1:
            working = re.sub(
                r"(?<!\*)\*\*([^\n*]{1,80})$",
                lambda m: f"<strong>{m.group(1).strip()}</strong>" if m.group(1).strip() else "",
                working,
            )
            working = re.sub(r"\*\*(?=\s*(?:$|[\）\)\]。，,；;]))", "", working)

    # 斜体 *text*（避开空白边缘与乘号）
    working = re.sub(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", working)
    # 删除线 ~~text~~
    working = re.sub(r"~~([^~\n]+?)~~", r"<del>\1</del>", working)

    # 5. 可点击引用脚标 [1] [2] -> 跳转至底部参考来源定位表
    if citations_count > 0:
        def _cite_repl(m: re.Match[str]) -> str:
            n = int(m.group(1))
            if 1 <= n <= citations_count:
                return f'<a class="cite-ref" href="#cite-{n}" title="查看参考来源 [{n}]">[{n}]</a>'
            return m.group(0)

        working = re.sub(r"\[(\d{1,3})\]", _cite_repl, working)

    # 6. 还原链接与行内代码
    working = re.sub(r"\uE000L(\d+)\uE001", lambda m: link_tokens[int(m.group(1))], working)
    working = re.sub(r"\uE000C(\d+)\uE001", lambda m: code_tokens[int(m.group(1))], working)
    return working


def _split_pipe_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [cell.strip() for cell in s.split("|")]


def _is_table_sep_line(line: str) -> bool:
    s = line.strip()
    if "|" not in s or "-" not in s:
        return False
    cells = _split_pipe_row(s)
    if not cells:
        return False
    return all(bool(re.match(r"^:?-{2,}:?$", c)) for c in cells)


def _parse_table_alignments(sep_line: str) -> List[str]:
    aligns: List[str] = []
    for c in _split_pipe_row(sep_line):
        left = c.startswith(":")
        right = c.endswith(":")
        if left and right:
            aligns.append("center")
        elif right:
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _classify_callout(raw_lines: List[str]) -> str:
    joined = " ".join(raw_lines).strip()
    clean = re.sub(r"[*_`>\s]+", "", joined)
    if any(k in clean for k in ("AI延伸补充", "延伸补充", "💡")):
        return "callout-ai"
    if any(k in clean for k in ("核心结论", "执行摘要", "总结")):
        return "callout-key"
    if any(k in clean for k in ("风控", "避坑", "注意", "警告", "风险")):
        return "callout-warn"
    if any(k in clean for k in ("承接前序", "说明", "背景")):
        return "callout-info"
    return "callout-default"


def render_markdown_to_html(
    md_text: str,
    citations_count: int = 0,
    strip_leading_h1: bool = False,
) -> Tuple[str, List[Dict[str, Any]], str]:
    """将 Markdown 完整安全地渲染为 HTML，返回 (html_body, toc_items, extracted_h1)。"""
    raw = str(md_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    n = len(lines)
    i = 0

    out: List[str] = []
    toc: List[Dict[str, Any]] = []
    extracted_h1 = ""
    sec_counter = 0

    def _is_block_starter(idx: int) -> bool:
        if idx >= n:
            return True
        ln = lines[idx]
        s = ln.strip()
        if not s:
            return True
        if re.match(r"^(?:```|~~~)", s):
            return True
        if re.match(r"^#{1,6}\s+", s):
            return True
        if re.match(r"^(?:[-*_]\s*){3,}$", s):
            return True
        if s.startswith(">"):
            return True
        if re.match(r"^[-*+]\s+", s) or re.match(r"^\d+[.)]\s+", s):
            return True
        if "|" in s and idx + 1 < n and _is_table_sep_line(lines[idx + 1]):
            return True
        return False

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 1. 围栏代码块 ```lang ... ```
        fence_m = re.match(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)\s*$", stripped)
        if fence_m:
            fence_char = fence_m.group(1)[0]
            fence_len = len(fence_m.group(1))
            lang = fence_m.group(2).strip()
            code_lines: List[str] = []
            i += 1
            while i < n:
                if re.match(rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$", lines[i]):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            lang_badge = f'<div class="code-lang">{html.escape(lang)}</div>' if lang else ""
            code_esc = html.escape("\n".join(code_lines), quote=False)
            out.append(f'<div class="code-wrap">{lang_badge}<pre class="code-block"><code>{code_esc}</code></pre></div>')
            continue

        # 2. 标题 #..####
        h_m = re.match(r"^(#{1,4})\s+(.+?)\s*#*\s*$", stripped)
        if h_m:
            level = len(h_m.group(1))
            raw_heading = h_m.group(2).strip()
            plain_heading = re.sub(r"[*_`]+", "", raw_heading).strip()
            if level == 1 and not extracted_h1:
                extracted_h1 = plain_heading
                if strip_leading_h1 and not out:
                    i += 1
                    continue
            sec_counter += 1
            anchor_id = f"sec-{sec_counter}"
            if level in (1, 2, 3):
                toc.append({"id": anchor_id, "level": level, "text": plain_heading})
            out.append(f'<h{level} id="{anchor_id}">{_render_inline_md(raw_heading, citations_count)}</h{level}>')
            i += 1
            continue

        # 3. 水平分隔线 --- / *** / ___
        if re.match(r"^(?:[-*_]\s*){3,}$", stripped):
            out.append('<hr class="md-hr">')
            i += 1
            continue

        # 4. GFM 管道表格
        if "|" in stripped and i + 1 < n and _is_table_sep_line(lines[i + 1]):
            headers = _split_pipe_row(stripped)
            aligns = _parse_table_alignments(lines[i + 1])
            i += 2
            body_rows: List[List[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                body_rows.append(_split_pipe_row(lines[i]))
                i += 1

            th_html = "".join(
                f'<th style="text-align:{aligns[c_idx] if c_idx < len(aligns) else "left"}">{_render_inline_md(h_cell, citations_count)}</th>'
                for c_idx, h_cell in enumerate(headers)
            )
            tr_html_list: List[str] = []
            for r_cells in body_rows:
                padded = r_cells + [""] * max(0, len(headers) - len(r_cells))
                tds = "".join(
                    f'<td style="text-align:{aligns[c_idx] if c_idx < len(aligns) else "left"}">{_render_inline_md(padded[c_idx], citations_count)}</td>'
                    for c_idx in range(len(headers))
                )
                tr_html_list.append(f"<tr>{tds}</tr>")
            out.append(
                f'<div class="table-wrap"><table class="md-table">'
                f"<thead><tr>{th_html}</tr></thead>"
                f"<tbody>{''.join(tr_html_list)}</tbody>"
                f"</table></div>"
            )
            continue

        # 5. 引用块 / 提示卡片 (> ...)
        if stripped.startswith(">"):
            q_lines: List[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            callout_cls = _classify_callout(q_lines)
            q_inner_html, _, _ = render_markdown_to_html(
                "\n".join(q_lines),
                citations_count=citations_count,
                strip_leading_h1=False,
            )
            out.append(f'<blockquote class="callout {callout_cls}">{q_inner_html}</blockquote>')
            continue

        # 6. 任务清单 (- [ ] / - [x])
        if re.match(r"^[-*+]\s+\[[ xX]\]\s+", stripped):
            task_items: List[str] = []
            while i < n and re.match(r"^\s*[-*+]\s+\[[ xX]\]\s+", lines[i]):
                tm = re.match(r"^\s*[-*+]\s+\[([ xX])\]\s+(.*)$", lines[i])
                checked = bool(tm and tm.group(1).lower() == "x")
                txt = tm.group(2) if tm else ""
                cls = "task-item checked" if checked else "task-item"
                box_mark = "&#10003;" if checked else ""
                task_items.append(
                    f'<li class="{cls}"><span class="task-box" aria-hidden="true">{box_mark}</span>'
                    f'<span class="task-text">{_render_inline_md(txt, citations_count)}</span></li>'
                )
                i += 1
            out.append(f'<ul class="task-list">{"".join(task_items)}</ul>')
            continue

        # 7. 无序列表 (- / * / +)
        if re.match(r"^[-*+]\s+", stripped):
            li_htmls: List[str] = []
            while i < n:
                cur_s = lines[i].strip()
                if not cur_s:
                    break
                if re.match(r"^[-*+]\s+\[[ xX]\]\s+", cur_s):
                    break
                um = re.match(r"^(\s*)[-*+]\s+(.*)$", lines[i])
                if not um:
                    break
                indent = len(um.group(1))
                sub_cls = ' class="sub-item"' if indent >= 2 else ""
                li_htmls.append(f"<li{sub_cls}>{_render_inline_md(um.group(2), citations_count)}</li>")
                i += 1
            out.append(f'<ul class="md-ul">{"".join(li_htmls)}</ul>')
            continue

        # 8. 有序列表 (1. / 2.)
        if re.match(r"^\d+[.)]\s+", stripped):
            li_htmls = []
            while i < n:
                cur_s = lines[i].strip()
                if not cur_s:
                    break
                om = re.match(r"^(\s*)\d+[.)]\s+(.*)$", lines[i])
                if not om:
                    break
                li_htmls.append(f"<li>{_render_inline_md(om.group(2), citations_count)}</li>")
                i += 1
            out.append(f'<ol class="md-ol">{"".join(li_htmls)}</ol>')
            continue

        # 9. 普通段落（合并连续文本行）
        para_lines: List[str] = [stripped]
        i += 1
        while i < n and not _is_block_starter(i):
            para_lines.append(lines[i].strip())
            i += 1
        para_html = "<br>".join(_render_inline_md(pl, citations_count) for pl in para_lines)
        out.append(f"<p>{para_html}</p>")

    return "\n".join(out), toc, extracted_h1


def _theme_css_vars(theme: str) -> str:
    if theme == "notion_paper":
        return """
    --bg: #FBFBF9;
    --sidebar-bg: #F7F6F3;
    --surface: #FFFFFF;
    --subtle: #F7F6F3;
    --border: #EAE8E3;
    --border-strong: #DCD9D1;
    --ink: #2F2E2B;
    --muted: #6E6B64;
    --accent: #2E64E5;
    --accent-soft: #EEF3FC;
    --hero-bg: #FFFFFF;
    --hero-ink: #2F2E2B;
    --hero-muted: #6E6B64;
    --hero-border: #EAE8E3;
    --th-bg: #F7F6F3;
    --zebra: #FAF9F6;
    --callout-ai-bg: #EEF4FC;
    --callout-ai-border: #2E64E5;
    --callout-key-bg: #EDF7F0;
    --callout-key-border: #1F6B43;
    --callout-warn-bg: #FEF8E8;
    --callout-warn-border: #C27803;
    --radius: 10px;
"""
    if theme == "print_clean":
        return """
    --bg: #FFFFFF;
    --sidebar-bg: #FFFFFF;
    --surface: #FFFFFF;
    --subtle: #F8F9FA;
    --border: #D9DDE3;
    --border-strong: #B8C0CC;
    --ink: #111827;
    --muted: #4B5563;
    --accent: #111827;
    --accent-soft: #F3F4F6;
    --hero-bg: #FFFFFF;
    --hero-ink: #111827;
    --hero-muted: #4B5563;
    --hero-border: #111827;
    --th-bg: #F3F4F6;
    --zebra: #FAFAFA;
    --callout-ai-bg: #F8F9FA;
    --callout-ai-border: #374151;
    --callout-key-bg: #F8F9FA;
    --callout-key-border: #111827;
    --callout-warn-bg: #F8F9FA;
    --callout-warn-border: #6B7280;
    --radius: 4px;
"""
    # 默认: business_tabler (Tabler 商业报告青绿/石板灰风格)
    return """
    --bg: #F4F7F9;
    --sidebar-bg: #FFFFFF;
    --surface: #FFFFFF;
    --subtle: #F8FAFC;
    --border: #E2E8F0;
    --border-strong: #CBD5E1;
    --ink: #0F172A;
    --muted: #475569;
    --accent: #0F766E;
    --accent-soft: #ECFDF5;
    --hero-bg: linear-gradient(135deg, #0F172A 0%, #134E4A 100%);
    --hero-ink: #FFFFFF;
    --hero-muted: rgba(255, 255, 255, 0.80);
    --hero-border: transparent;
    --th-bg: #F0FDFA;
    --zebra: #F8FAFC;
    --callout-ai-bg: #F0FDFA;
    --callout-ai-border: #0F766E;
    --callout-key-bg: #EFF6FF;
    --callout-key-border: #2563EB;
    --callout-warn-bg: #FFFBEB;
    --callout-warn-border: #D97706;
    --radius: 12px;
"""


def _conversation_blocks(turns, toc):
    """Namespace each turn's citations and headings within the report template."""
    blocks = []
    for i, turn in enumerate(turns, 1):
        query = str(turn.get("query") or "")
        refs = _normalize_items(turn)
        prefix = f"turn-{i}"
        toc.append({"id": prefix, "level": 2, "text": f"{i}. {query[:34]}"})
        answer, _, _ = render_markdown_to_html(
            str(turn.get("answer") or ""), citations_count=len(refs), strip_leading_h1=False
        )
        answer = answer.replace('href="#cite-', f'href="#{prefix}-cite-').replace(' id="', f' id="{prefix}-')
        # Keep user links as text in an offline archive.
        answer = re.sub(r'<a href="[^"]*" target="_blank"[^>]*>(.*?)</a>', r'\1', answer)
        edited = " · 已人工编辑" if turn.get("edited") else ""
        blocks.extend([
            f'<section class="report-card report-prose" id="{prefix}">',
            f'<span class="src-badge">第 {i} 轮{edited}</span>',
            f'<h2 style="white-space:pre-wrap">{html.escape(query)}</h2>', answer,
        ])
        if turn.get("error"):
            blocks.append(f'<p>未完成 · {html.escape(str(turn["error"]))}</p>')
        blocks.append(f'<h3>本轮来源 · {len(refs)}</h3>')
        for n, ref in enumerate(refs, 1):
            name = html.escape(str(ref.get("file_name") or ref.get("title") or "来源"))
            loc = html.escape(str(ref.get("location") or ""))
            path = html.escape(str(ref.get("source") or ""))
            snippet = html.escape(str(ref.get("content") or ref.get("snippet") or ""))
            blocks.append(
                f'<div class="cite-row" id="{prefix}-cite-{n}"><strong>[{n}] {name}</strong> {loc}'
                f'<div class="src-path">{path}</div><p style="white-space:pre-wrap">{snippet}</p></div>'
            )
        blocks.append("</section>")
    return blocks


def export_html(payload: Dict[str, Any]) -> Tuple[str, bytes]:
    kind = str(payload.get("kind") or "search")
    raw_title = str(payload.get("title") or "星空本地知识大脑导出").strip()
    query = str(payload.get("query") or "").strip()
    answer = str(payload.get("answer") or "").strip()
    edited = bool(payload.get("edited", False))
    model_name = str(payload.get("model_name") or "").strip()
    boundary_label = str(payload.get("boundary_label") or "").strip()
    theme = normalize_html_theme(payload.get("theme") or payload.get("template") or "business_tabler")
    items = _normalize_items(payload)
    exported_at = time.strftime("%Y-%m-%d %H:%M:%S")
    esc = html.escape

    rendered_answer_html = ""
    toc_items: List[Dict[str, Any]] = []
    extracted_h1 = ""
    if answer:
        rendered_answer_html, toc_items, extracted_h1 = render_markdown_to_html(
            answer,
            citations_count=len(items),
            strip_leading_h1=True,
        )

    # 自动提取报告真实 H1 作为文档标题，避免把冗长的原始追问指令直接当主标题
    doc_title = extracted_h1 or raw_title or "星空本地知识大脑报告"
    show_query_subtitle = bool(query and query != doc_title)

    kpi_pills: List[str] = []
    kpi_pills.append(f'<span class="kpi-pill">导出时间：{esc(exported_at)}</span>')
    if model_name:
        kpi_pills.append(f'<span class="kpi-pill">模型：{esc(model_name)}</span>')
    if boundary_label:
        kpi_pills.append(f'<span class="kpi-pill">边界：{esc(boundary_label)}</span>')
    if items:
        unique_docs = len({str(it.get("source") or it.get("file_name") or i) for i, it in enumerate(items)})
        kpi_pills.append(f'<span class="kpi-pill">参考出处：{len(items)} 条片段 / {unique_docs} 份文档</span>')
    if edited:
        kpi_pills.append('<span class="kpi-pill kpi-edited">已人工核对编辑</span>')

    blocks: List[str] = []
    if kind == "conversation":
        turns = payload.get("turns") or []
        kpi_pills.append(f'<span class="kpi-pill">完整对话 · {len(turns)} 轮</span>')
        blocks.extend(_conversation_blocks(turns, toc_items))
    if rendered_answer_html:
        blocks.append(f'<section class="report-card report-prose" id="sec-body">{rendered_answer_html}</section>')

    if items:
        sec_label = "便签贴合集" if kind == "notes" else "参考来源与原文定位"
        toc_items.append({"id": "sec-sources", "level": 2, "text": f"{sec_label} ({len(items)})"})
        src_rows: List[str] = []
        for idx, it in enumerate(items, 1):
            fn = esc(str(it.get("file_name") or it.get("title") or f"条目 {idx}"))
            cat = esc(str(it.get("category") or it.get("tag") or ""))
            loc = esc(str(it.get("location") or "正文"))
            src = esc(str(it.get("source") or ""))
            score = it.get("score")
            body = esc(str(it.get("content") or it.get("snippet") or "").strip()).replace("\n", "<br>")
            meta_badges = []
            if cat:
                meta_badges.append(f'<span class="src-badge">{cat}</span>')
            if loc:
                meta_badges.append(f'<span class="src-badge src-loc">{loc}</span>')
            if score is not None and score != "":
                meta_badges.append(f'<span class="src-badge src-score">相关度 {esc(str(score))}</span>')
            path_line = f'<div class="src-path">{src}</div>' if src else ""
            src_rows.append(
                f'<tr id="cite-{idx}" class="cite-row">'
                f'<td class="cite-num">[{idx}]</td>'
                f'<td class="cite-file"><strong>{fn}</strong><div class="src-badges">{"".join(meta_badges)}</div>{path_line}</td>'
                f'<td class="cite-snippet">{body}</td>'
                f"</tr>"
            )
        blocks.append(
            f'<section class="report-card" id="sec-sources">'
            f'<h2 class="sources-heading">{sec_label}（共 {len(items)} 条）</h2>'
            f'<div class="table-wrap"><table class="md-table sources-table">'
            f'<thead><tr><th style="width:58px">编号</th><th style="width:34%">文档与定位</th><th>原文片段摘录</th></tr></thead>'
            f"<tbody>{''.join(src_rows)}</tbody>"
            f"</table></div></section>"
        )

    toc_html = ""
    if toc_items:
        toc_links = "".join(
            f'<a class="toc-link lvl-{int(t["level"])}" href="#{esc(t["id"])}">{esc(t["text"])}</a>'
            for t in toc_items
        )
        toc_html = (
            '<aside class="toc-sidebar" aria-label="章节目录">'
            '<div class="toc-card">'
            '<div class="toc-title">章节目录</div>'
            f'<nav class="toc-nav">{toc_links}</nav>'
            "</div></aside>"
        )

    query_sub_html = (
        f'<div class="hero-query">关联提问：{esc(query)}</div>'
        if show_query_subtitle
        else ""
    )

    theme_vars = _theme_css_vars(theme)
    has_toc_cls = "has-toc" if toc_html else "no-toc"

    doc_html = f"""<!DOCTYPE html>
<html lang="zh-CN" data-export-theme="{esc(theme)}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(doc_title)}</title>
<style>
  :root {{{theme_vars}
    --font-sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", Roboto, sans-serif;
    --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }}
  * {{ box-sizing: border-box; }}
  html {{ scroll-behavior: smooth; }}
  body {{
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--font-sans);
    font-size: 15px;
    line-height: 1.78;
    -webkit-font-smoothing: antialiased;
  }}
  .page-shell {{
    max-width: 1240px;
    margin: 0 auto;
    padding: 28px 22px 64px;
  }}
  .report-hero {{
    background: var(--hero-bg);
    color: var(--hero-ink);
    border: 1px solid var(--hero-border);
    border-radius: var(--radius);
    padding: 26px 30px;
    margin-bottom: 22px;
  }}
  .hero-eyebrow {{
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
    color: var(--hero-muted);
    margin-bottom: 8px;
  }}
  .report-hero h1 {{
    margin: 0 0 10px;
    font-size: 25px;
    line-height: 1.32;
    letter-spacing: -0.02em;
    color: var(--hero-ink);
  }}
  .hero-query {{
    font-size: 13px;
    color: var(--hero-muted);
    margin-bottom: 12px;
    line-height: 1.55;
  }}
  .kpi-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }}
  .kpi-pill {{
    font-size: 11.5px;
    padding: 3px 10px;
    border-radius: 999px;
    background: rgba(148, 163, 184, 0.16);
    border: 1px solid rgba(148, 163, 184, 0.28);
    color: var(--hero-ink);
  }}
  .kpi-edited {{
    background: rgba(16, 185, 129, 0.18);
    border-color: rgba(16, 185, 129, 0.42);
  }}
  .content-grid {{
    display: grid;
    grid-template-columns: 240px minmax(0, 1fr);
    gap: 22px;
    align-items: start;
  }}
  .content-grid.no-toc {{ grid-template-columns: minmax(0, 1fr); }}
  .toc-sidebar {{ position: sticky; top: 20px; }}
  .toc-card {{
    background: var(--sidebar-bg);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 14px 14px 16px;
  }}
  .toc-title {{
    font-size: 12px;
    font-weight: 700;
    color: var(--muted);
    letter-spacing: 0.03em;
    margin-bottom: 10px;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--border);
  }}
  .toc-nav {{
    display: flex;
    flex-direction: column;
    gap: 4px;
    max-height: calc(100vh - 120px);
    overflow-y: auto;
  }}
  .toc-link {{
    font-size: 12.5px;
    line-height: 1.45;
    color: var(--muted);
    text-decoration: none;
    padding: 4px 8px;
    border-radius: 6px;
    transition: background 0.12s, color 0.12s;
  }}
  .toc-link:hover {{ background: var(--accent-soft); color: var(--accent); }}
  .toc-link.lvl-2 {{ font-weight: 600; color: var(--ink); }}
  .toc-link.lvl-3 {{ padding-left: 18px; font-size: 12px; }}
  .main-col {{ min-width: 0; display: flex; flex-direction: column; gap: 18px; }}
  .report-card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 26px 32px;
  }}
  .report-prose h1 {{
    font-size: 21px;
    margin: 22px 0 12px;
    padding-bottom: 8px;
    border-bottom: 1.5px solid var(--border);
    line-height: 1.35;
  }}
  .report-prose h2, .sources-heading {{
    font-size: 17.5px;
    margin: 24px 0 12px;
    padding-left: 11px;
    border-left: 3.5px solid var(--accent);
    line-height: 1.4;
    color: var(--ink);
  }}
  .report-prose h2:first-child, .sources-heading {{ margin-top: 0; }}
  .report-prose h3 {{
    font-size: 15.5px;
    margin: 18px 0 8px;
    font-weight: 700;
    color: var(--ink);
  }}
  .report-prose h4 {{
    font-size: 14.5px;
    margin: 14px 0 6px;
    font-weight: 650;
    color: var(--muted);
  }}
  .report-prose p {{ margin: 0 0 12px; }}
  .report-prose p:last-child {{ margin-bottom: 0; }}
  .report-prose strong {{ font-weight: 700; color: var(--ink); }}
  .report-prose a {{ color: var(--accent); text-decoration: none; }}
  .report-prose a:hover {{ text-decoration: underline; }}
  .md-ul, .md-ol {{ padding-left: 22px; margin: 8px 0 14px; }}
  .md-ul li, .md-ol li {{ margin-bottom: 6px; }}
  .md-ul li.sub-item {{ margin-left: 16px; list-style-type: circle; }}
  .task-list {{ list-style: none; padding-left: 2px; margin: 10px 0 16px; display: flex; flex-direction: column; gap: 7px; }}
  .task-item {{ display: flex; align-items: flex-start; gap: 9px; line-height: 1.65; }}
  .task-box {{
    width: 17px;
    height: 17px;
    border-radius: 4px;
    border: 1.5px solid var(--border-strong);
    background: var(--surface);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 11px;
    font-weight: 700;
    color: #FFFFFF;
    margin-top: 4px;
    flex-shrink: 0;
  }}
  .task-item.checked .task-box {{ background: var(--accent); border-color: var(--accent); }}
  .task-item.checked .task-text {{ color: var(--muted); text-decoration: line-through; }}
  .md-hr {{ border: none; border-top: 1px solid var(--border); margin: 20px 0; }}
  .callout {{
    margin: 14px 0;
    padding: 13px 16px;
    border-left: 3.5px solid var(--accent);
    border-radius: 0 8px 8px 0;
    background: var(--subtle);
    color: var(--ink);
  }}
  .callout p:last-child {{ margin-bottom: 0; }}
  .callout-ai {{ background: var(--callout-ai-bg); border-left-color: var(--callout-ai-border); }}
  .callout-key {{ background: var(--callout-key-bg); border-left-color: var(--callout-key-border); }}
  .callout-warn {{ background: var(--callout-warn-bg); border-left-color: var(--callout-warn-border); }}
  .callout-info {{ background: var(--subtle); border-left-color: var(--border-strong); }}
  .table-wrap {{
    width: 100%;
    overflow-x: auto;
    margin: 14px 0;
    border: 1px solid var(--border);
    border-radius: 8px;
  }}
  .md-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13.5px;
    font-variant-numeric: tabular-nums;
  }}
  .md-table th, .md-table td {{
    padding: 9px 12px;
    border-bottom: 1px solid var(--border);
    border-right: 1px solid var(--border);
    vertical-align: top;
    line-height: 1.6;
  }}
  .md-table th:last-child, .md-table td:last-child {{ border-right: none; }}
  .md-table tbody tr:last-child td {{ border-bottom: none; }}
  .md-table th {{ background: var(--th-bg); font-weight: 700; color: var(--ink); }}
  .md-table tbody tr:nth-child(even) {{ background: var(--zebra); }}
  .md-table tbody tr:hover {{ background: var(--accent-soft); }}
  .code-wrap {{
    margin: 14px 0;
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
    background: var(--subtle);
  }}
  .code-lang {{
    font-family: var(--font-mono);
    font-size: 11px;
    color: var(--muted);
    padding: 4px 12px;
    border-bottom: 1px solid var(--border);
    background: var(--th-bg);
  }}
  .code-block {{
    margin: 0;
    padding: 13px 15px;
    overflow-x: auto;
    font-family: var(--font-mono);
    font-size: 12.8px;
    line-height: 1.6;
  }}
  .report-prose code {{
    font-family: var(--font-mono);
    font-size: 12.8px;
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--subtle);
    border: 1px solid var(--border);
  }}
  .code-block code {{ padding: 0; border: none; background: transparent; }}
  .cite-ref {{
    display: inline-block;
    font-size: 11px;
    font-weight: 700;
    line-height: 1.35;
    padding: 0 5px;
    margin: 0 2px;
    border-radius: 4px;
    background: var(--accent-soft);
    color: var(--accent);
    border: 1px solid var(--border);
    text-decoration: none;
    vertical-align: super;
  }}
  .cite-ref:hover {{ background: var(--accent); color: #FFFFFF; text-decoration: none; }}
  .cite-row:target {{ background: var(--accent-soft) !important; outline: 2px solid var(--accent); }}
  .cite-num {{ font-weight: 700; color: var(--accent); font-family: var(--font-mono); white-space: nowrap; }}
  .src-badges {{ display: flex; flex-wrap: wrap; gap: 5px; margin: 5px 0; }}
  .src-badge {{
    font-size: 11px;
    padding: 1px 7px;
    border-radius: 999px;
    background: var(--subtle);
    border: 1px solid var(--border);
    color: var(--muted);
  }}
  .src-loc {{ background: var(--accent-soft); color: var(--accent); }}
  .src-path {{ font-family: var(--font-mono); font-size: 11px; color: var(--muted); word-break: break-all; margin-top: 4px; }}
  .cite-snippet {{ font-size: 13px; color: var(--ink); word-break: break-word; }}
  footer {{
    text-align: center;
    color: var(--muted);
    font-size: 12px;
    margin-top: 28px;
  }}
  @media (max-width: 920px) {{
    .content-grid {{ grid-template-columns: minmax(0, 1fr); }}
    .toc-sidebar {{ position: static; }}
    .report-card {{ padding: 20px 18px; }}
  }}
  @media print {{
    body {{ background: #FFFFFF; font-size: 11pt; line-height: 1.62; color: #111111; }}
    .page-shell {{ max-width: none; padding: 0; }}
    .toc-sidebar {{ display: none !important; }}
    .content-grid {{ display: block; }}
    .report-hero {{
      background: #FFFFFF !important;
      color: #111111 !important;
      border: none;
      border-bottom: 2px solid #111111;
      border-radius: 0;
      padding: 0 0 12px;
      margin-bottom: 16px;
    }}
    .report-hero h1, .hero-eyebrow, .hero-query, .kpi-pill {{ color: #111111 !important; }}
    .report-card {{ border: none; padding: 8px 0; }}
    .report-prose h2, .sources-heading {{ page-break-after: avoid; }}
    .md-table, .callout, .code-wrap, .cite-row {{ page-break-inside: avoid; }}
    @page {{ size: A4; margin: 15mm; }}
  }}
</style>
</head>
<body>
  <div class="page-shell">
    <header class="report-hero">
      <div class="hero-eyebrow">星空本地知识大脑 · 离线出版级单文件报告</div>
      <h1>{esc(doc_title)}</h1>
      {query_sub_html}
      <div class="kpi-row">{"".join(kpi_pills)}</div>
    </header>
    <div class="content-grid {has_toc_cls}">
      {toc_html}
      <main class="main-col">
        {"".join(blocks)}
      </main>
    </div>
    <footer>本报告由星空本地知识大脑于本机离线生成，所有引用编号与文件路径均可直接回溯本机原文件。</footer>
  </div>
</body>
</html>
"""
    filename = f"{_safe_export_stem(doc_title)}.html"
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
