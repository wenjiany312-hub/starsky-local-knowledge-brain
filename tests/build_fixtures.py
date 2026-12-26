"""生成 tests/fixtures/ 下的纯合成脱敏测试夹具（中文双页 PDF、扫描版无文本 PDF、含表格 DOCX、多 Sheet XLSX、MD、TXT）。"""
from __future__ import annotations

import zlib
from pathlib import Path

import docx
import openpyxl

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _build_pdf_bytes(objects: list[bytes]) -> bytes:
    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for idx, obj in enumerate(objects, 1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii"))
        buf.extend(obj)
        buf.extend(b"\nendobj\n")
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(buf)


def create_chinese_multipage_pdf(out_path: Path) -> None:
    """构造含真实中文 UTF-16BE + ToUnicode CMap 的双页 PDF（同时兼容 pypdfium2 与 pypdf 提取）。"""
    page1_lines = [
        "星空本地知识大脑合成测试文档第一页",
        "核心指标：季度复购率达到 38.5%，退货率控制在 2.1% 以内。",
        "关键词：库存周转天数 45 天，供应链安全水位。",
    ]
    page2_lines = [
        "第二页：数据安全与离线检索规范",
        "纯本地关键词直搜完全不调用外部模型，支持毫秒级定位页码。",
        "严格离线开关开启后将拦截非本机外发请求。",
    ]

    # 收集所有字符并分配 1-based glyph IDs
    all_chars = sorted(set("".join(page1_lines + page2_lines)))
    char_to_gid = {ch: idx + 1 for idx, ch in enumerate(all_chars)}

    def encode_tj(line: str) -> bytes:
        hex_str = "".join(f"{char_to_gid[ch]:04X}" for ch in line)
        return f"<{hex_str}> Tj".encode("ascii")

    cmap_lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0001> <FFFF>",
        "endcodespacerange",
        f"{len(all_chars)} beginbfchar",
    ]
    for ch in all_chars:
        gid = char_to_gid[ch]
        cmap_lines.append(f"<{gid:04X}> <{ord(ch):04X}>")
    cmap_lines.extend(
        [
            "endbfchar",
            "endcmap",
            "CMapName currentdict /CMap defineresource pop",
            "end",
            "end",
        ]
    )
    cmap_stream = "\n".join(cmap_lines).encode("ascii")

    def make_content_stream(lines: list[str]) -> bytes:
        ops = [b"BT", b"/F1 12 Tf", b"50 740 Td", b"20 TL"]
        for i, ln in enumerate(lines):
            if i > 0:
                ops.append(b"T*")
            ops.append(encode_tj(ln))
        ops.append(b"ET")
        return b"\n".join(ops)

    s1 = make_content_stream(page1_lines)
    s2 = make_content_stream(page2_lines)

    objects = [
        # 1: Catalog
        b"<< /Type /Catalog /Pages 2 0 R >>",
        # 2: Pages
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        # 3: Page 1
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 8 0 R >>",
        # 4: Page 2
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 9 0 R >>",
        # 5: Type0 Font
        b"<< /Type /Font /Subtype /Type0 /BaseFont /SyntheticCN /Encoding /Identity-H /DescendantFonts [6 0 R] /ToUnicode 7 0 R >>",
        # 6: CIDFont
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /SyntheticCN /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 1000 >>",
        # 7: ToUnicode CMap
        f"<< /Length {len(cmap_stream)} >>\nstream\n".encode("ascii") + cmap_stream + b"\nendstream",
        # 8: Page 1 stream
        f"<< /Length {len(s1)} >>\nstream\n".encode("ascii") + s1 + b"\nendstream",
        # 9: Page 2 stream
        f"<< /Length {len(s2)} >>\nstream\n".encode("ascii") + s2 + b"\nendstream",
    ]
    out_path.write_bytes(_build_pdf_bytes(objects))


def create_scanned_image_only_pdf(out_path: Path) -> None:
    """构造无任何文本操作符的 1 页纯图片 PDF，用于测试扫描版 PDF 检测。"""
    # 2x2 灰度图像数据
    raw_img = zlib.compress(bytes([200, 180, 160, 140]))
    content = b"q 200 0 0 200 100 500 cm /Im0 Do Q"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>",
        f"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode /Length {len(raw_img)} >>\nstream\n".encode(
            "ascii"
        )
        + raw_img
        + b"\nendstream",
        f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"\nendstream",
    ]
    out_path.write_bytes(_build_pdf_bytes(objects))


def create_docx_with_table(out_path: Path) -> None:
    d = docx.Document()
    d.add_heading("脱敏运营复盘与预算方案", level=1)
    d.add_paragraph("本文件为合成测试夹具，用于验证 Word 正文与表格提取能力。目标毛利率不低于 28%。")
    table = d.add_table(rows=3, cols=3)
    headers = ["品类代号", "目标广告占比ACOS", "安全库存天数"]
    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h
    rows_data = [
        ["SKU-ALPHA-01", "18.5%", "60天"],
        ["SKU-BETA-02", "22.0%", "45天"],
    ]
    for r_idx, r_vals in enumerate(rows_data, 1):
        for c_idx, val in enumerate(r_vals):
            table.rows[r_idx].cells[c_idx].text = val
    d.save(str(out_path))


def create_multisheet_xlsx(out_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "费用测算"
    ws1.append(["项目", "单件成本(USD)", "备注"])
    ws1.append(["头程海运", 2.45, "美西快船合成数据"])
    ws1.append(["尾程配送", 4.10, "标准件尺寸"])

    ws2 = wb.create_sheet("关键词清单")
    ws2.append(["词根", "周搜索量", "转化建议"])
    ws2.append(["桌面收纳盒", 14200, "主图突出分层结构"])
    ws2.append(["防潮密封罐", 9800, "副图展示硅胶密封圈"])

    ws3 = wb.create_sheet("供应商交期")
    ws3.append(["工厂代号", "打样周期", "大货交期"])
    ws3.append(["SUP-EAST-01", "5天", "18天"])

    ws4 = wb.create_sheet("第四页补充")
    ws4.append(["验收项", "阈值"])
    ws4.append(["跌落测试", "1.2米六面无破损"])

    wb.save(str(out_path))
    wb.close()


def create_md_and_txt(md_dir: Path, txt_dir: Path) -> None:
    (md_dir / "sop_notes.md").write_text(
        "# 本地知识整理 SOP（合成测试）\n\n"
        "## 检索规范\n"
        "遇到指标核对问题时，优先使用纯本地直搜核查原始页码与表格，确认「头程海运」与「跌落测试」标准。\n\n"
        "## 导出规范\n"
        "整理完成后可一键导出 Markdown、离线 HTML、Excel 与 PNG 卡片。\n",
        encoding="utf-8",
    )
    (txt_dir / "meeting_summary.txt").write_text(
        "周会纪要（脱敏合成样本）\n"
        "1. 本周重点跟进 SKU-ALPHA-01 的包装升级与跌落测试验收。\n"
        "2. 严格离线防出境模式需保证外网域名 100% 被代码拦截。\n",
        encoding="utf-8",
    )


def build_all() -> Path:
    docs_a = FIXTURES_DIR / "folder_ops"
    docs_b = FIXTURES_DIR / "folder_tech"
    docs_a.mkdir(parents=True, exist_ok=True)
    docs_b.mkdir(parents=True, exist_ok=True)

    create_chinese_multipage_pdf(docs_a / "quarterly_report_cn.pdf")
    create_scanned_image_only_pdf(docs_a / "scanned_image_only.pdf")
    create_docx_with_table(docs_a / "budget_plan.docx")
    create_multisheet_xlsx(docs_a / "cost_and_keywords.xlsx")
    create_md_and_txt(docs_b, docs_b)
    return FIXTURES_DIR


if __name__ == "__main__":
    d = build_all()
    print(f"Fixtures created at: {d}")
