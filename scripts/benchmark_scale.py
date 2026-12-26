"""星空本地知识大脑 · 多规模分层合成脱敏语料性能压测脚本 (scripts/benchmark_scale.py)。

支持单规模 (`--count 1000`) 与多规模分层 (`--tiers 100,1000,10000`) 压测：
- 仅在独立临时目录生成 100% 合成脱敏多格式文档，并隔离 STARSKY_DATA_DIR，测完自动彻底清理；
- 分离报告：全量冷建库耗时与吞吐、增量更新耗时、Recall@5 检索准确度、多轮本地 FTS5 直搜 P50/P95/Max 延迟、
  进程峰值 RSS 内存与 SQLite 磁盘占用；明确区分纯本地检索指标与 AI 生成/远端网络延迟；
- 分层模式 (`--tiers`) 自动为每个规模拉起独立子进程，确保每档峰值 RSS (ru_maxrss) 互不污染。

用法示例：
  .venv/bin/python scripts/benchmark_scale.py --count 1000
  .venv/bin/python scripts/benchmark_scale.py --tiers 100,1000,10000
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime
import io
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import docx
import openpyxl
from pptx import Presentation
from pptx.util import Inches

import app_paths
import config_io
import exporter
import indexer
from vector_engine import KnowledgeEngine

# 10 种格式比例分配（总和 1.0）
FORMAT_WEIGHTS: List[Tuple[str, float]] = [
    ("md", 0.28),
    ("txt", 0.22),
    ("json", 0.10),
    ("html", 0.09),
    ("csv", 0.09),
    ("docx", 0.07),
    ("xlsx", 0.05),
    ("xmind", 0.04),
    ("pptx", 0.03),
    ("pdf", 0.03),
]

DEPARTMENTS = [
    "供应链部",
    "选品研发部",
    "广告投放组",
    "仓储物流组",
    "品质合规组",
    "财务测算组",
    "视觉设计组",
    "客服复盘组",
]

TOPICS = [
    ("库存周转与补货模型", "安全库存天数控制在 45 天以内，海运快船头程周期 16 天，断货预警阈值 14 天。"),
    ("广告 ACOS 与否定词策略", "精准匹配预算占比 55%，点击超过 15 次无转化词加入精准否定，目标 ACOS 18.5%。"),
    ("质检与跌落测试标准", "出货前按 AQL 2.5 抽检，执行 1.2 米六面跌落测试，干燥剂克重不低于 10g。"),
    ("产品差异化与差评治理", "针对密封圈松动与说明书字号偏小问题进行结构升级，目标退货率低于 2.1%。"),
    ("现金流与毛利率核算", "单件采购成本 3.20 USD，尾程配送费 4.10 USD，目标净利润率保持在 22% 以上。"),
    ("本地离线知识检索规范", "纯本地 SQLite FTS5 毫秒直搜零外发，严格离线模式下代码层硬拦截外部域名请求。"),
    ("新品冷启动与评价节奏", "新品首月自然流占比目标 42%，主图点击率 CTR 基准 0.85%，转化率 CVR 基准 14.2%。"),
    ("思维导图与跨团队复盘", "季度复盘采用多画布结构梳理风控边界、渠道 ROI 分配与供应商大货交期承诺。"),
]


def _get_peak_rss_mb() -> float:
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS 返回字节，Linux 返回 KiB
        if sys.platform == "darwin":
            return round(usage / (1024 * 1024), 2)
        return round(usage / 1024.0, 2)
    except Exception:
        return 0.0


def _collect_hardware_info() -> Dict[str, Any]:
    cpu = platform.processor() or platform.machine()
    ram_gb: Any = "unknown"
    if sys.platform == "darwin":
        try:
            brand = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
            if brand:
                cpu = brand
        except Exception:
            pass
        try:
            mem_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip())
            ram_gb = round(mem_bytes / (1024 ** 3), 1)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        kb = int(line.split()[1])
                        ram_gb = round(kb / (1024 * 1024), 1)
                        break
        except Exception:
            pass
    return {
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpu": cpu,
        "ram_gb": ram_gb,
        "python": platform.python_version(),
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _allocate_counts(total: int) -> Dict[str, int]:
    total = max(len(FORMAT_WEIGHTS), int(total))
    counts: Dict[str, int] = {}
    assigned = 0
    for fmt, w in FORMAT_WEIGHTS:
        n = max(1, int(round(total * w)))
        counts[fmt] = n
        assigned += n
    diff = total - assigned
    counts["md"] = max(1, counts["md"] + diff)
    return counts


def _make_doc_payload(doc_idx: int) -> Dict[str, Any]:
    dept = DEPARTMENTS[doc_idx % len(DEPARTMENTS)]
    topic_title, topic_detail = TOPICS[doc_idx % len(TOPICS)]
    sku = f"SKU-{doc_idx:04d}"
    warehouse = f"WH-LAX-{(doc_idx % 8) + 1:02d}"
    quarter = f"2026-Q{(doc_idx % 4) + 1}"
    acos = round(14.0 + (doc_idx % 12) * 0.75, 2)
    margin = round(21.0 + (doc_idx % 15) * 0.65, 2)
    lead_days = 14 + (doc_idx % 20)
    body = (
        f"文档编号 DOC-{doc_idx:04d}｜归属部门：{dept}｜季度：{quarter}｜目标产品：{sku}｜仓库：{warehouse}。\n"
        f"主题：{topic_title}。{topic_detail}\n"
        f"实测脱敏指标：目标广告占比 ACOS {acos}%，目标毛利率 {margin}%，大货交期 {lead_days} 天。\n"
        f"补充执行细则：针对 {sku} 在 {warehouse} 仓的季度盘点，需核对装箱清单、条码清晰度与退货原因分类，"
        f"确保纯本地检索能够精确命中编号 DOC-{doc_idx:04d} 与部门关键字「{dept}」。"
    )
    return {
        "doc_idx": doc_idx,
        "doc_id": f"DOC-{doc_idx:04d}",
        "dept": dept,
        "topic_title": topic_title,
        "topic_detail": topic_detail,
        "sku": sku,
        "warehouse": warehouse,
        "quarter": quarter,
        "acos": acos,
        "margin": margin,
        "lead_days": lead_days,
        "body": body,
    }


def _build_pdf_bytes(objects: List[bytes]) -> bytes:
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


def _write_synthetic_pdf(path: Path, payload: Dict[str, Any]) -> None:
    lines = [
        f"合成压测报告 {payload['doc_id']} - {payload['sku']}",
        f"部门：{payload['dept']} 仓库：{payload['warehouse']} 季度：{payload['quarter']}",
        f"主题：{payload['topic_title']} ACOS {payload['acos']}% 毛利率 {payload['margin']}%",
        payload["topic_detail"],
    ]
    all_chars = sorted(set("".join(lines)))
    char_to_gid = {ch: idx + 1 for idx, ch in enumerate(all_chars)}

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
        cmap_lines.append(f"<{char_to_gid[ch]:04X}> <{ord(ch):04X}>")
    cmap_lines.extend(
        ["endbfchar", "endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    )
    cmap_stream = "\n".join(cmap_lines).encode("ascii")

    ops = [b"BT", b"/F1 12 Tf", b"50 740 Td", b"20 TL"]
    for i, ln in enumerate(lines):
        if i > 0:
            ops.append(b"T*")
        hex_str = "".join(f"{char_to_gid[ch]:04X}" for ch in ln)
        ops.append(f"<{hex_str}> Tj".encode("ascii"))
    ops.append(b"ET")
    content_stream = b"\n".join(ops)

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 7 0 R >>",
        b"<< /Type /Font /Subtype /Type0 /BaseFont /BenchCN /Encoding /Identity-H /DescendantFonts [5 0 R] /ToUnicode 6 0 R >>",
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /BenchCN /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 1000 >>",
        f"<< /Length {len(cmap_stream)} >>\nstream\n".encode("ascii") + cmap_stream + b"\nendstream",
        f"<< /Length {len(content_stream)} >>\nstream\n".encode("ascii") + content_stream + b"\nendstream",
    ]
    path.write_bytes(_build_pdf_bytes(objects))


def _write_synthetic_doc(folder: Path, fmt: str, payload: Dict[str, Any]) -> Path:
    stem = f"{payload['doc_id'].lower()}_{payload['sku'].lower()}"
    out_path = folder / f"{stem}.{fmt}"

    if fmt == "md":
        out_path.write_text(
            f"# {payload['topic_title']} ({payload['doc_id']})\n\n"
            f"## 关键指标\n\n{payload['body']}\n\n"
            f"## 复盘结论\n\n保持本地离线直搜与数据安全边界，定期跟进 {payload['sku']} 库存状态。\n",
            encoding="utf-8",
        )
    elif fmt == "txt":
        out_path.write_text(payload["body"] + "\n", encoding="utf-8")
    elif fmt == "json":
        out_path.write_text(
            json.dumps(
                {
                    "doc_id": payload["doc_id"],
                    "department": payload["dept"],
                    "sku": payload["sku"],
                    "warehouse": payload["warehouse"],
                    "quarter": payload["quarter"],
                    "metrics": {
                        "acos_pct": payload["acos"],
                        "margin_pct": payload["margin"],
                        "lead_time_days": payload["lead_days"],
                    },
                    "summary": payload["topic_detail"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    elif fmt == "html":
        out_path.write_text(
            f"<!DOCTYPE html><html lang='zh-CN'><head><meta charset='UTF-8'>"
            f"<title>{payload['doc_id']} {payload['topic_title']}</title>"
            f"<style>.n{{display:none}}</style><script>var _x=1;</script></head>"
            f"<body><h1>{payload['topic_title']}</h1><p>{payload['body']}</p></body></html>",
            encoding="utf-8",
        )
    elif fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["文档编号", "部门", "SKU", "仓库", "ACOS(%)", "毛利率(%)", "说明"])
        w.writerow([
            payload["doc_id"],
            payload["dept"],
            payload["sku"],
            payload["warehouse"],
            payload["acos"],
            payload["margin"],
            payload["topic_detail"],
        ])
        out_path.write_text(buf.getvalue(), encoding="utf-8")
    elif fmt == "docx":
        d = docx.Document()
        d.add_heading(f"{payload['doc_id']} {payload['topic_title']}", level=1)
        d.add_paragraph(payload["body"])
        tbl = d.add_table(rows=2, cols=3)
        tbl.rows[0].cells[0].text = "产品编号"
        tbl.rows[0].cells[1].text = "仓库编码"
        tbl.rows[0].cells[2].text = "目标ACOS"
        tbl.rows[1].cells[0].text = payload["sku"]
        tbl.rows[1].cells[1].text = payload["warehouse"]
        tbl.rows[1].cells[2].text = f"{payload['acos']}%"
        d.save(str(out_path))
    elif fmt == "xlsx":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "指标汇总"
        ws.append(["编号", "部门", "SKU", "仓库", "ACOS", "毛利率"])
        ws.append([payload["doc_id"], payload["dept"], payload["sku"], payload["warehouse"], payload["acos"], payload["margin"]])
        ws2 = wb.create_sheet("执行说明")
        ws2.append(["主题", "详情"])
        ws2.append([payload["topic_title"], payload["topic_detail"]])
        wb.save(str(out_path))
        wb.close()
    elif fmt == "xmind":
        sheets = [
            {
                "id": f"s-{payload['doc_idx']}",
                "title": f"{payload['dept']}导图",
                "rootTopic": {
                    "id": "r1",
                    "title": f"{payload['doc_id']} {payload['topic_title']}",
                    "children": {
                        "attached": [
                            {
                                "id": "c1",
                                "title": f"目标产品 {payload['sku']}",
                                "notes": {"plain": {"content": payload["body"]}},
                            }
                        ]
                    },
                },
            }
        ]
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("content.json", json.dumps(sheets, ensure_ascii=False))
    elif fmt == "pptx":
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = f"{payload['doc_id']} {payload['topic_title']}"
        slide.placeholders[1].text = payload["body"]
        slide.notes_slide.notes_text_frame.text = f"演讲者备注：{payload['sku']} 归属 {payload['dept']}"
        prs.save(str(out_path))
    elif fmt == "pdf":
        _write_synthetic_pdf(out_path, payload)
    else:
        raise ValueError(f"Unsupported format: {fmt}")

    return out_path


def _build_recall_ground_truth(doc_count: int, sample_size: int = 20) -> List[Tuple[str, str]]:
    """构造带已知标准答案文档 ID 的检索准确度 (Recall@5) 测试集。"""
    n = max(1, int(doc_count))
    step = max(1, n // max(1, sample_size))
    pairs: List[Tuple[str, str]] = []
    idx = 1
    while idx <= n and len(pairs) < sample_size:
        dept = DEPARTMENTS[idx % len(DEPARTMENTS)]
        doc_id = f"DOC-{idx:04d}"
        sku = f"SKU-{idx:04d}"
        # 交替测试编号精准检索与「部门 + SKU」复合语义检索
        if len(pairs) % 2 == 0:
            q = f"{doc_id} {dept}"
        else:
            q = f"{sku} {dept}"
        pairs.append((q, doc_id.lower()))
        idx += step
    return pairs


def _build_50_benchmark_queries(doc_count: int) -> List[str]:
    base = [
        "库存周转",
        "安全库存天数",
        "广告 ACOS",
        "精准否定",
        "跌落测试",
        "AQL 2.5",
        "密封圈",
        "退货率",
        "毛利率",
        "尾程配送费",
        "纯本地 SQLite FTS5",
        "严格离线模式",
        "新品冷启动",
        "自然流占比",
        "思维导图",
        "供应商大货交期",
        "供应链部",
        "选品研发部",
        "广告投放组",
        "仓储物流组",
        "品质合规组",
        "财务测算组",
        "视觉设计组",
        "客服复盘组",
        "WH-LAX-01",
        "WH-LAX-02",
        "WH-LAX-03",
        "WH-LAX-04",
        "WH-LAX-05",
        "WH-LAX-06",
        "WH-LAX-07",
        "WH-LAX-08",
        "2026-Q1",
        "2026-Q2",
        "2026-Q3",
        "2026-Q4",
        "海运快船",
        "干燥剂克重",
        "装箱清单",
        "条码清晰度",
        "DOC-0001",
        f"DOC-{max(1, doc_count // 5):04d}",
        f"DOC-{max(1, doc_count // 2):04d}",
        f"DOC-{max(1, (doc_count * 3) // 4):04d}",
        f"DOC-{max(1, doc_count - 1):04d}",
        "SKU-0001",
        f"SKU-{max(1, doc_count // 4):04d}",
        f"SKU-{max(1, doc_count // 2):04d}",
        f"SKU-{max(1, doc_count - 2):04d}",
        "CVR 基准 14.2%",
    ]
    return base[:50]


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 3)
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(sorted_vals[int(k)], 3)
    val = sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)
    return round(val, 3)


def _dir_sqlite_size_mb(brain_dir: Path) -> Tuple[float, float]:
    sqlite_bytes = 0
    for name in ("index.sqlite", "index.sqlite-wal", "index.sqlite-shm"):
        p = brain_dir / name
        if p.exists():
            sqlite_bytes += p.stat().st_size
    docs_json = brain_dir / "documents.json"
    docs_bytes = docs_json.stat().st_size if docs_json.exists() else 0
    return round(sqlite_bytes / (1024 * 1024), 3), round(docs_bytes / (1024 * 1024), 3)


def run_benchmark(
    doc_count: int = 1000,
    workdir: str | Path = "/tmp/starsky_bench_1000",
    keep_workdir: bool = False,
    enable_vector: bool = False,
    quiet: bool = False,
    search_runs: int = 1,
) -> Dict[str, Any]:
    base_dir = Path(workdir).resolve()
    if base_dir.exists():
        shutil.rmtree(base_dir, ignore_errors=True)
    corpus_dir = base_dir / "corpus"
    data_dir = base_dir / "user_data"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    old_data_dir_env = os.environ.get("STARSKY_DATA_DIR")
    os.environ["STARSKY_DATA_DIR"] = str(data_dir)

    try:
        # 1. 生成多格式合成脱敏文档
        t_gen0 = time.perf_counter()
        fmt_counts = _allocate_counts(doc_count)
        subfolders = [corpus_dir / f"dept_{i:02d}" for i in range(8)]
        for sf in subfolders:
            sf.mkdir(parents=True, exist_ok=True)

        created_paths: List[Path] = []
        idx = 1
        for fmt, cnt in fmt_counts.items():
            for _ in range(cnt):
                payload = _make_doc_payload(idx)
                sf = subfolders[(idx - 1) % len(subfolders)]
                fp = _write_synthetic_doc(sf, fmt, payload)
                created_paths.append(fp)
                idx += 1
        gen_sec = round(time.perf_counter() - t_gen0, 3)

        # 配置独立临时 data_dir（压测脚本覆盖全 10 种格式含 JSON，显式开启开发者格式）
        cfg_file = app_paths.ensure_config_exists()
        config_io.upsert_source(cfg_file, str(corpus_dir))
        config_io.save_enabled_extensions(cfg_file, include_dev=True)
        config_io.update_section(cfg_file, "SYSTEM", {"enable_vector": "true" if enable_vector else "false"})

        # 2. 全量扫描与建库
        full_events: List[Tuple[str, int, str, Dict[str, Any]]] = []

        def _cb(status: str, pct: int, msg: str, data: Dict[str, Any] | None = None):
            full_events.append((status, pct, msg, data or {}))

        t_full0 = time.perf_counter()
        sink = io.StringIO()
        if quiet:
            with contextlib.redirect_stdout(sink):
                ok, full_msg = indexer.build_index(callback=_cb, enable_vector=enable_vector)
        else:
            ok, full_msg = indexer.build_index(callback=_cb, enable_vector=enable_vector)
        full_sec = round(time.perf_counter() - t_full0, 3)
        if not ok:
            raise RuntimeError(f"全量建库失败: {full_msg}")

        done_data = next((e[3] for e in reversed(full_events) if e[0] == "done"), {})
        total_files = int(done_data.get("files") or len(created_paths))
        total_chunks = int(done_data.get("chunks") or 0)
        docs_per_sec = round(total_files / max(full_sec, 1e-6), 2)
        chunks_per_sec = round(total_chunks / max(full_sec, 1e-6), 2)

        # 3. 增量更新实测（修改 1 份 + 新增 1 份）
        target_mod = next((p for p in created_paths if p.suffix == ".md"), created_paths[0])
        time.sleep(0.02)
        target_mod.write_text(
            target_mod.read_text(encoding="utf-8")
            + "\n\n## 增量更新验证标记\n本次增量修改加入唯一锚点词：BENCH_MODIFIED_TOKEN_9981。\n",
            encoding="utf-8",
        )
        added_doc = subfolders[0] / "bench_incremental_added.md"
        added_doc.write_text(
            "# 新增增量压测文档\n\n新增文档唯一锚点词：BENCH_ADDED_TOKEN_7742，验证千篇库毫秒级增量入库。\n",
            encoding="utf-8",
        )

        inc_events: List[Tuple[str, int, str, Dict[str, Any]]] = []

        def _inc_cb(status: str, pct: int, msg: str, data: Dict[str, Any] | None = None):
            inc_events.append((status, pct, msg, data or {}))

        t_inc0 = time.perf_counter()
        if quiet:
            with contextlib.redirect_stdout(sink):
                ok_inc, inc_msg = indexer.build_index(callback=_inc_cb, enable_vector=enable_vector)
        else:
            ok_inc, inc_msg = indexer.build_index(callback=_inc_cb, enable_vector=enable_vector)
        inc_sec = round(time.perf_counter() - t_inc0, 3)
        if not ok_inc:
            raise RuntimeError(f"增量扫描失败: {inc_msg}")
        inc_done = next((e[3] for e in reversed(inc_events) if e[0] == "done"), {})

        # 4. SQLite FTS5 纯本地关键词直搜延迟（50 条真实 CN/EN/ID 查询 × 多轮）+ Recall@5 准确度
        eng = KnowledgeEngine(auto_load=True)
        # 校验增量文档与修改文档均可命中
        mod_hit = eng.search_local("BENCH_MODIFIED_TOKEN_9981", top_k=5, use_vector="off")
        add_hit = eng.search_local("BENCH_ADDED_TOKEN_7742", top_k=5, use_vector="off")
        if not mod_hit["results"] or not add_hit["results"]:
            raise RuntimeError("增量更新验证失败：未能检索到修改或新增的文档锚点")

        # 4a. Recall@5 检索准确度评估（针对已知标准答案文档）
        gt_pairs = _build_recall_ground_truth(len(created_paths), sample_size=20)
        recall_hits = 0
        for gt_q, expected_doc_stem in gt_pairs:
            gt_res = eng.search_local(gt_q, top_k=5, use_vector="off")
            top5_names = [str(r.get("file_name") or "").lower() for r in gt_res.get("results", [])[:5]]
            if any(expected_doc_stem in fn for fn in top5_names):
                recall_hits += 1
        recall_at_5_pct = round((recall_hits / max(1, len(gt_pairs))) * 100.0, 1)

        # 4b. 多轮本地查询延迟统计 (P50 / P95 / Max)
        queries = _build_50_benchmark_queries(len(created_paths))
        runs = max(1, int(search_runs))
        latencies_ms: List[float] = []
        hits_count = 0
        sample_export_results: List[Dict[str, Any]] = []
        for run_idx in range(runs):
            for q in queries:
                t_q0 = time.perf_counter()
                res = eng.search_local(q, top_k=20, use_vector="off")
                dt_ms = (time.perf_counter() - t_q0) * 1000.0
                latencies_ms.append(dt_ms)
                if res["results"]:
                    if run_idx == 0:
                        hits_count += 1
                        if len(sample_export_results) < 50:
                            sample_export_results.extend(res["results"])

        # 取 50 条真实命中结果用于大规模导出测速
        big_search = eng.search_local("库存周转 供应链", top_k=50, use_vector="off")
        export_items = big_search["results"] if len(big_search["results"]) >= 20 else sample_export_results[:50]

        lat_sorted = sorted(latencies_ms)
        search_metrics = {
            "unique_queries": len(queries),
            "runs": runs,
            "query_count": len(queries),
            "total_executions": len(latencies_ms),
            "hit_queries": hits_count,
            "hit_rate_pct": round((hits_count / max(1, len(queries))) * 100.0, 1),
            "recall_at_5_queries": len(gt_pairs),
            "recall_at_5_hits": recall_hits,
            "recall_at_5_pct": recall_at_5_pct,
            "p50_ms": _percentile(lat_sorted, 50),
            "p95_ms": _percentile(lat_sorted, 95),
            "max_ms": round(max(lat_sorted) if lat_sorted else 0.0, 3),
            "avg_ms": round(statistics.mean(lat_sorted) if lat_sorted else 0.0, 3),
        }

        # 5. 大规模检索结果导出耗时（MD / HTML / CSV / XLSX）
        export_payload = {
            "kind": "search",
            "title": f"千篇压测检索导出_{len(export_items)}条",
            "query": "库存周转 供应链",
            "items": export_items,
        }
        export_metrics: Dict[str, Dict[str, Any]] = {}
        for fmt_name, fn in [
            ("md", exporter.export_markdown),
            ("html", exporter.export_html),
            ("csv", exporter.export_csv),
            ("xlsx", exporter.export_xlsx),
        ]:
            t_e0 = time.perf_counter()
            _, raw_bytes = fn(export_payload)
            dt_ms = round((time.perf_counter() - t_e0) * 1000.0, 2)
            export_metrics[fmt_name] = {
                "elapsed_ms": dt_ms,
                "size_kb": round(len(raw_bytes) / 1024.0, 2),
                "rows": len(export_items),
            }

        # 6. 峰值内存与索引磁盘占用
        sqlite_mb, docs_json_mb = _dir_sqlite_size_mb(app_paths.get_brain_data_dir())
        peak_rss_mb = _get_peak_rss_mb()

        return {
            "ok": True,
            "scope_note": "所有耗时均为纯本地 SQLite FTS5 建库与检索实测，不包含 AI 大模型推理与远端云端网络延迟。",
            "hardware": _collect_hardware_info(),
            "corpus": {
                "requested_docs": doc_count,
                "generated_docs": len(created_paths),
                "format_breakdown": fmt_counts,
                "generation_sec": gen_sec,
            },
            "full_scan": {
                "elapsed_sec": full_sec,
                "elapsed_ms": round(full_sec * 1000.0, 1),
                "indexed_files": total_files,
                "indexed_chunks": total_chunks,
                "docs_per_sec": docs_per_sec,
                "chunks_per_sec": chunks_per_sec,
                "vector_enabled": enable_vector,
            },
            "incremental_scan": {
                "modified_docs": 1,
                "added_docs": 1,
                "elapsed_sec": inc_sec,
                "elapsed_ms": round(inc_sec * 1000.0, 1),
                "parsed_files": int(inc_done.get("parsed_files") or 0),
                "reused_files": int(inc_done.get("reused_files") or 0),
                "verified_searchable": True,
            },
            "search_fts5": search_metrics,
            "resources": {
                "peak_rss_mb": peak_rss_mb,
                "sqlite_index_mb": sqlite_mb,
                "documents_json_mb": docs_json_mb,
                "total_index_disk_mb": round(sqlite_mb + docs_json_mb, 3),
            },
            "export": export_metrics,
        }
    finally:
        if old_data_dir_env is None:
            os.environ.pop("STARSKY_DATA_DIR", None)
        else:
            os.environ["STARSKY_DATA_DIR"] = old_data_dir_env
        if not keep_workdir and base_dir.exists():
            shutil.rmtree(base_dir, ignore_errors=True)


def render_markdown_report(report: Dict[str, Any]) -> str:
    hw = report["hardware"]
    corp = report["corpus"]
    fs = report["full_scan"]
    inc = report["incremental_scan"]
    s = report["search_fts5"]
    res = report["resources"]
    exp = report["export"]

    fmt_str = " / ".join(f".{k}×{v}" for k, v in corp["format_breakdown"].items())
    lines = [
        f"## 星空本地知识大脑 · 规模化性能实测报告（{corp['generated_docs']} 份合成脱敏文档）",
        "",
        f"- **测试环境**：{hw['cpu']} · {hw['ram_gb']} GB RAM · {hw['os']} ({hw['arch']}) · Python {hw['python']}",
        f"- **测试时间**：{hw['timestamp']}（纯本地 SQLite FTS5 模式，测试数据 100% 合成脱敏，测完已自动清理临时目录）",
        f"- **语料构成**：{fmt_str}",
        "",
        "| 压测维度 | 实测指标 |",
        "| :--- | :--- |",
        f"| **全量扫描建库** | `{fs['elapsed_sec']} s`（{fs['indexed_files']} 份文档 / {fs['indexed_chunks']} 条切片，吞吐 `{fs['docs_per_sec']} 篇/秒`、`{fs['chunks_per_sec']} 切片/秒`） |",
        f"| **增量更新（改 1 + 增 1）** | `{inc['elapsed_sec']} s`（新解析 `{inc['parsed_files']}` 份，指纹复用 `{inc['reused_files']}` 份） |",
        f"| **FTS5 本地直搜延迟（{s['unique_queries']} 词 × {s['runs']} 轮 = {s['total_executions']} 次）** | P50 `{s['p50_ms']} ms` · P95 `{s['p95_ms']} ms` · Max `{s['max_ms']} ms` |",
        f"| **本地检索准确度** | Recall@5 `{s['recall_at_5_pct']}%`（{s['recall_at_5_hits']}/{s['recall_at_5_queries']}）· 通用查询命中率 `{s['hit_rate_pct']}%` |",
        f"| **内存与磁盘占用** | 进程峰值 RSS `{res['peak_rss_mb']} MB` · SQLite 索引 `{res['sqlite_index_mb']} MB`（含元数据总计 `{res['total_index_disk_mb']} MB`） |",
        f"| **大规模导出（{exp['md']['rows']} 条结果）** | MD `{exp['md']['elapsed_ms']} ms` · HTML `{exp['html']['elapsed_ms']} ms` · CSV `{exp['csv']['elapsed_ms']} ms` · XLSX `{exp['xlsx']['elapsed_ms']} ms` |",
        "",
        "> **指标边界说明**：以上全部数据均为纯本地索引与 FTS5 检索实测，**不含**云端或本地大模型的 AI 生成耗时及网络往返延迟。",
    ]
    return "\n".join(lines)


def run_layered_benchmark(
    tiers: List[int],
    workdir_prefix: str = "/tmp/starsky_bench_tier",
    enable_vector: bool = False,
    search_runs: int = 3,
) -> Dict[str, Any]:
    """分层运行多规模压测：每个规模使用独立子进程隔离测量真实峰值 RSS，并自动清理临时目录。"""
    tier_reports: List[Dict[str, Any]] = []
    for cnt in tiers:
        wd = f"{workdir_prefix}_{cnt}"
        cmd = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--count",
            str(int(cnt)),
            "--workdir",
            wd,
            "--runs",
            str(int(search_runs)),
            "--json",
        ]
        if enable_vector:
            cmd.append("--with-vector")
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=True)
        tier_reports.append(json.loads(proc.stdout))

    return {
        "ok": True,
        "scope_note": "以下全部为纯本地冷建库、增量更新与 SQLite FTS5 检索实测（各档独立子进程隔离测量 RSS），不包含 AI 模型推理与远端网络延迟。",
        "hardware": _collect_hardware_info(),
        "tiers": [int(c) for c in tiers],
        "results": tier_reports,
    }


def render_layered_markdown_report(layered: Dict[str, Any]) -> str:
    hw = layered["hardware"]
    rows = layered["results"]
    lines = [
        "## 星空本地知识大脑 · 多规模分层性能实测报告（100 / 1,000 / 10,000 篇合成脱敏文档）",
        "",
        f"- **实测硬件**：{hw['cpu']} · {hw['ram_gb']} GB RAM · {hw['os']} ({hw['arch']}) · Python {hw['python']}",
        f"- **实测时间**：{hw['timestamp']}（纯本地 SQLite FTS5 模式，100% 合成脱敏 10 格式文档，各档独立子进程隔离测 RSS，测完自动清理）",
        "- **严格区分边界**：以下全部指标均为**纯本地建库与本地检索耗时**，不含大模型 AI 生成时间与远端网络往返延迟；不同设备硬件、单篇体量（如超大 PDF/XLSX）会导致实测值波动。",
        "",
        "| 文档规模 | 全量冷建库耗时 / 吞吐 | 增量更新（改1+增1） | Recall@5 / 命中率 | 本地直搜 P50 / P95 / Max | 峰值 RSS 内存 | SQLite 磁盘占用 |",
        "| ---: | :--- | :--- | :--- | :--- | ---: | ---: |",
    ]
    for rep in rows:
        corp = rep["corpus"]
        fs = rep["full_scan"]
        inc = rep["incremental_scan"]
        s = rep["search_fts5"]
        res = rep["resources"]
        lines.append(
            f"| **{corp['generated_docs']:,} 篇**（{fs['indexed_chunks']:,} 切片） "
            f"| `{fs['elapsed_sec']} s`（`{fs['docs_per_sec']} 篇/s`） "
            f"| `{inc['elapsed_sec']} s`（`{inc['elapsed_ms']} ms`） "
            f"| `{s['recall_at_5_pct']}%` / `{s['hit_rate_pct']}%` "
            f"| `{s['p50_ms']}` / `{s['p95_ms']}` / `{s['max_ms']} ms` "
            f"| `{res['peak_rss_mb']} MB` "
            f"| `{res['sqlite_index_mb']} MB` |"
        )
    return "\n".join(lines)


def main(argv: List[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="星空本地知识大脑 · 多规模合成脱敏语料性能压测")
    parser.add_argument("--count", type=int, default=1000, help="单次压测合成文档总数（默认 1000）")
    parser.add_argument("--tiers", type=str, default="", help="多规模分层列表，如 100,1000,10000（各档独立子进程隔离）")
    parser.add_argument("--runs", type=int, default=0, help="检索延迟重复轮次（单规模默认 1 轮，--tiers 分层默认 3 轮）")
    parser.add_argument("--workdir", type=str, default="/tmp/starsky_bench_1000", help="临时压测目录（测完自动清理）")
    parser.add_argument("--keep-workdir", action="store_true", help="保留临时压测目录供排障")
    parser.add_argument("--with-vector", action="store_true", help="启用本地向量化建库")
    parser.add_argument("--json", action="store_true", help="仅向 stdout 输出 JSON 报告")
    parser.add_argument("--json-out", type=str, default="", help="将 JSON 报告写入指定路径")
    parser.add_argument("--md-out", type=str, default="", help="将 Markdown 报告写入指定路径")
    args = parser.parse_args(argv)

    if args.tiers.strip():
        tier_nums = [int(x.strip()) for x in args.tiers.split(",") if x.strip()]
        layered = run_layered_benchmark(
            tiers=tier_nums,
            enable_vector=args.with_vector,
            search_runs=args.runs if args.runs > 0 else 3,
        )
        md_text = render_layered_markdown_report(layered)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(layered, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.md_out:
            Path(args.md_out).write_text(md_text + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(layered, ensure_ascii=False, indent=2))
        else:
            print(md_text)
            print("\n--- JSON SUMMARY ---")
            print(json.dumps(layered, ensure_ascii=False, indent=2))
        return 0

    report = run_benchmark(
        doc_count=args.count,
        workdir=args.workdir,
        keep_workdir=args.keep_workdir,
        enable_vector=args.with_vector,
        quiet=bool(args.json),
        search_runs=args.runs if args.runs > 0 else 1,
    )
    md_text = render_markdown_report(report)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.md_out:
        Path(args.md_out).write_text(md_text + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(md_text)
        print("\n--- JSON SUMMARY ---")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
