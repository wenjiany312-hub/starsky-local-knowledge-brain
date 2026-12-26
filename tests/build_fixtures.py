"""生成 tests/fixtures/ 下的纯合成脱敏测试夹具（中文双页 PDF、扫描版无文本 PDF、含表格 DOCX、多 Sheet XLSX、MD、TXT）。"""
from __future__ import annotations

import json
import zipfile
import zlib
from pathlib import Path

import docx
import openpyxl
from pptx import Presentation
from pptx.util import Inches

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


def create_modern_xmind(out_path: Path) -> None:
    """构造新版 XMind (content.json) 合成思维导图：多画布、多级分支、标签与节点备注。"""
    sheets = [
        {
            "id": "sheet-ops-01",
            "title": "新品推广导图",
            "rootTopic": {
                "id": "root-1",
                "title": "核心策略",
                "children": {
                    "attached": [
                        {
                            "id": "t-ad",
                            "title": "广告投放",
                            "labels": ["重点", "P0"],
                            "children": {
                                "attached": [
                                    {
                                        "id": "t-neg",
                                        "title": "否定词规则",
                                        "notes": {
                                            "plain": {
                                                "content": "点击超过15次无转化且曝光大于500的词及时加入精准否定。"
                                            }
                                        },
                                    },
                                    {
                                        "id": "t-bid",
                                        "title": "竞价节奏",
                                        "notes": {
                                            "plain": {
                                                "content": "新品前14天保持稳定预算，避免频繁大额调价。"
                                            }
                                        },
                                    },
                                ]
                            },
                        },
                        {
                            "id": "t-listing",
                            "title": "视觉优化",
                            "children": {
                                "attached": [
                                    {
                                        "id": "t-main",
                                        "title": "主图点击率提升",
                                        "labels": ["CTR"],
                                    }
                                ]
                            },
                        },
                    ]
                },
            },
        },
        {
            "id": "sheet-risk-02",
            "title": "合规检查清单",
            "rootTopic": {
                "id": "root-2",
                "title": "风控边界",
                "children": {
                    "attached": [
                        {
                            "id": "t-priv",
                            "title": "本地数据零出境",
                            "notes": {
                                "plain": {
                                    "content": "使用纯本地检索与严格离线模式保障私有知识库安全。"
                                }
                            },
                        }
                    ]
                },
            },
        },
    ]
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.json", json.dumps(sheets, ensure_ascii=False, indent=2))
        zf.writestr("metadata.json", json.dumps({"creator": {"name": "SyntheticTest"}}, ensure_ascii=False))


def create_legacy_xmind(out_path: Path) -> None:
    """构造老版 XMind 8 (content.xml) 合成思维导图，验证向后兼容。"""
    xml_text = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<xmap-content xmlns="urn:xmind:xmap:xmlns:content:2.0" version="2.0">
  <sheet id="legacy-sheet-1">
    <title>老版架构画布</title>
    <topic id="legacy-root">
      <title>供应链复盘</title>
      <children>
        <topics type="attached">
          <topic id="legacy-sub-1">
            <title>海运时效监控</title>
            <labels><label>物流</label></labels>
            <notes><plain>美西慢船备货安全冗余按25天计算。</plain></notes>
          </topic>
        </topics>
      </children>
    </topic>
  </sheet>
</xmap-content>
"""
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.xml", xml_text.encode("utf-8"))


def create_launch_pptx(out_path: Path) -> None:
    """构造多页合成 PPTX（含标题正文、表格、演讲者备注）。"""
    prs = Presentation()

    # 第 1 页：标题与要点
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])
    slide1.shapes.title.text = "春季新品发布复盘（合成测试）"
    slide1.placeholders[1].text = "目标转化率 CVR 达到 14.2%，首月自然流占比超过 42%。"
    slide1.notes_slide.notes_text_frame.text = "演讲者备注：开场先强调纯本地复盘数据已脱敏。"

    # 第 2 页：含数据表格与演讲者备注
    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "各渠道预算与 ROI 分配表"
    table_shape = slide2.shapes.add_table(3, 3, Inches(0.8), Inches(1.8), Inches(8.0), Inches(2.2))
    tbl = table_shape.table
    rows = [
        ["渠道名称", "季度预算", "目标 ROI"],
        ["站内精准词", "$12,000", "3.8"],
        ["站外达人测评", "$4,500", "2.9"],
    ]
    for r_i, row in enumerate(rows):
        for c_i, val in enumerate(row):
            tbl.cell(r_i, c_i).text = val
    slide2.notes_slide.notes_text_frame.text = "演讲者提示：站外达人测评需在发布前两周锁定档期。"

    prs.save(str(out_path))


def create_guide_html(out_path: Path) -> None:
    """构造含 <script>/<style> 干扰标签与中文正文的合成 HTML 文档。"""
    html_content = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>离线运营手册快照</title>
  <style>.hidden-noise { color: red; font-size: 99px; }</style>
  <script>window.__NOISE_SECRET_SCRIPT__ = "should_not_be_indexed";</script>
</head>
<body>
  <h1>仓储与质检实操指南</h1>
  <p>每批次出货前须执行 <strong>AQL 2.5 抽检标准</strong>，重点核验密封圈气密性与条码清晰度。</p>
  <ul>
    <li>外箱唛头必须同时标注 SKU 编码与箱规重量。</li>
    <li>防潮干燥剂克重不低于 10g。</li>
  </ul>
</body>
</html>
"""
    out_path.write_text(html_content, encoding="utf-8")


def create_config_json(out_path: Path) -> None:
    """构造结构化 JSON 合成文档。"""
    data = {
        "catalog_name": "星空合成参数目录",
        "version": "2026.2",
        "warehouses": [
            {"code": "WH-LAX-01", "region": "美西洛杉矶", "lead_time_days": 16},
            {"code": "WH-ONT-02", "region": "美西安大略", "lead_time_days": 19},
        ],
        "quality_policy": {
            "drop_test_height_m": 1.2,
            "return_rate_ceiling_pct": 2.5,
        },
    }
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def build_all(force: bool = True) -> Path:
    docs_a = FIXTURES_DIR / "folder_ops"
    docs_b = FIXTURES_DIR / "folder_tech"
    docs_a.mkdir(parents=True, exist_ok=True)
    docs_b.mkdir(parents=True, exist_ok=True)

    targets = [
        (docs_a / "quarterly_report_cn.pdf", create_chinese_multipage_pdf),
        (docs_a / "scanned_image_only.pdf", create_scanned_image_only_pdf),
        (docs_a / "budget_plan.docx", create_docx_with_table),
        (docs_a / "cost_and_keywords.xlsx", create_multisheet_xlsx),
        (docs_a / "launch_deck.pptx", create_launch_pptx),
        (docs_b / "product_mindmap.xmind", create_modern_xmind),
        (docs_b / "legacy_mindmap.xmind", create_legacy_xmind),
        (docs_b / "guide_snapshot.html", create_guide_html),
        (docs_b / "config_catalog.json", create_config_json),
    ]
    for path, builder in targets:
        if force or not path.exists():
            builder(path)

    if force or not (docs_b / "sop_notes.md").exists() or not (docs_b / "meeting_summary.txt").exists():
        create_md_and_txt(docs_b, docs_b)
    return FIXTURES_DIR


if __name__ == "__main__":
    d = build_all()
    print(f"Fixtures created at: {d}")
