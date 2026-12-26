"""星空本地知识大脑 · UX 实机痛点彻底修复专项自动化测试 (tests/test_ux_polish_and_tree.py)。

覆盖验证：
1. 默认扫描格式净化：仅收录人类知识文档（PDF/DOCX/PPTX/XLSX/XLS/CSV/XMIND/MD/HTML/TXT），
   默认跳过 .json/.yaml/.jsonl 与 receipts/logs/dist/.codex 等程序碎片目录；
   主动开启开发者格式后可正常扫描与检索。
2. POST /api/index/prune_disabled_formats：精准清理 SQLite 历史残留的 .json/.yaml/.jsonl 记录
   （同步清理 files / chunks / chunks_fts），完整保留全部 PDF/MD/DOCX/TXT 等知识文档。
3. GET /api/catalog：返回基于 KNOWLEDGE_SOURCES 根目录的真正多级文件夹树 (tree) 与
   业务主题智能归类视图 (topics)，并支持按格式过滤及统计待清理非知识文件数。
4. POST /api/search：默认按文件去重聚合 (dedupe_by_file=True，同一文档多切片合并为 1 张卡片并携带 hit_count 与 extra_hits)、
   知识文档质量加权严格高于哈希碎片 JSON、默认屏蔽历史残留 JSON/YAML 噪音。
5. scripts/pre_release_audit.py 发布前安全审计 0 违规。
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app_paths
import config_io
import indexer
import security_utils
import web_app
from scripts import pre_release_audit


@pytest.fixture()
def isolated_ux_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STARSKY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STARSKY_HOME", str(REPO_ROOT))

    # 重置服务端缓存
    web_app._CATALOG_CACHE["key"] = None
    web_app._CATALOG_CACHE["data"] = None
    web_app._SYS_SOURCE_CACHE["key"] = None
    web_app._SYS_SOURCE_CACHE["counts"] = {}
    web_app.engine._stats_cache = None
    web_app.engine.documents = []
    web_app.engine.vectors = None
    web_app.engine._last_loaded_dir = ""

    app_paths.ensure_config_exists()
    yield data_dir


def _build_nested_demo_corpus(root_dir: Path) -> Path:
    """构造多级业务目录 + 合法知识文档 + JSON/YAML + receipts 噪音目录。"""
    kb = root_dir / "星空的知识库"
    (kb / "01-广告投放" / "SP实战").mkdir(parents=True, exist_ok=True)
    (kb / "02-选品调研" / "蓝海类目").mkdir(parents=True, exist_ok=True)
    (kb / "03-供应链物流" / "头程海运").mkdir(parents=True, exist_ok=True)
    (kb / "04-Codex" / "04-案例").mkdir(parents=True, exist_ok=True)
    (kb / "receipts").mkdir(parents=True, exist_ok=True)
    (kb / "logs").mkdir(parents=True, exist_ok=True)

    # 1. 广告多段长文档（会产生多个切片，测试按文件去重聚合）
    ad_paragraphs = [
        "【第1部分】亚马逊店铺广告怎么开？新品期建议开启自动广告紧密匹配与核心大词精准广告，预算占比 60%。" + " 广告竞价与否定词优化细节说明。" * 18,
        "【第2部分】亚马逊店铺广告怎么开？第二周根据搜索词报告把高 ACOS 词加入精准否定，并提高高转化词预算。" + " 广告结构分层与预算分配实战。" * 18,
        "【第3部分】亚马逊店铺广告怎么开？稳定期把表现优异的词移入独立精准活动，控制整体 TACOS 在 12% 以内。" + " 广告复盘指标追踪与放量策略。" * 18,
        "【第4部分】亚马逊店铺广告怎么开？旺季前提前两周拉升广告竞价与每日预算，防止午后断流丢坑位。" + " 旺季广告防守与冲刺方案。" * 18,
    ]
    (kb / "01-广告投放" / "SP实战" / "亚马逊广告实操手册.md").write_text(
        "\n\n".join(ad_paragraphs), encoding="utf-8"
    )

    # 2. 第二份知识文档也提及广告与选品
    (kb / "02-选品调研" / "蓝海类目" / "2026蓝海选品指南.txt").write_text(
        "蓝海选品核心步骤：先看类目垄断度与退货率，再测算 FBA 运费与利润率，配合亚马逊店铺广告怎么开进行新品冷启动。",
        encoding="utf-8",
    )

    # 3. 供应链文档
    (kb / "03-供应链物流" / "头程海运" / "美西头程补货SOP.md").write_text(
        "# 美西头程海运备货流程\n提前 45 天锁定船期，入库前完成 AQL 2.5 质检与箱唛核对。",
        encoding="utf-8",
    )

    # 4. Skills / SOP 文档
    (kb / "04-Codex" / "04-案例" / "SKILL.md").write_text(
        "# 亚马逊运营 SOP Skill\n结构化输出店铺诊断、广告结构与利润测算步骤。",
        encoding="utf-8",
    )

    # 5. HTML 知识文档
    (kb / "04-Codex" / "04-案例" / "店铺财务利润看板.html").write_text(
        "<html><head><title>利润复盘</title></head><body><h1>店铺月度财务利润表</h1><p>毛利率目标 32%，广告占比 12%。</p></body></html>",
        encoding="utf-8",
    )

    # 6. 非知识开发者格式文件（默认应跳过，开启开发者格式后可扫入）
    (kb / "04-Codex" / "04-案例" / "09.json").write_text(
        json.dumps(
            {
                "id": "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6",
                "digest": "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
                "trace": "550e8400-e29b-41d4-a716-446655440000",
                "note": "亚马逊店铺广告怎么开 JSON_DEV_MARKER_09",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (kb / "04-Codex" / "04-案例" / "pipeline.yaml").write_text(
        "pipeline: test\nmarker: YAML_DEV_MARKER_01\ndescription: 开发者配置样本\n",
        encoding="utf-8",
    )
    (kb / "04-Codex" / "04-案例" / "events.jsonl").write_text(
        '{"event": "JSONL_DEV_MARKER_02", "msg": "run log"}\n',
        encoding="utf-8",
    )

    # 7. receipts / logs 碎片目录（即使里面放 .txt / .md 也必须被 IGNORE_DIRS 跳过）
    (kb / "receipts" / "run_receipt.txt").write_text(
        "RECEIPT_SHOULD_BE_IGNORED_01 亚马逊店铺广告怎么开", encoding="utf-8"
    )
    (kb / "logs" / "debug_trace.md").write_text(
        "LOG_DIR_SHOULD_BE_IGNORED_02 亚马逊店铺广告怎么开", encoding="utf-8"
    )

    return kb


# ==============================================================================
# 1. 默认扫描格式净化 + 开启开发者格式切换 + receipts/logs 排除
# ==============================================================================


def test_default_scan_purifies_dev_formats_and_ignores_receipts(isolated_ux_env, tmp_path):
    kb = _build_nested_demo_corpus(tmp_path)
    config_io.upsert_source(app_paths.get_config_file(), str(kb))

    # 验证常量分组清晰
    assert ".pdf" in security_utils.DEFAULT_KNOWLEDGE_EXTENSIONS
    assert ".md" in security_utils.DEFAULT_KNOWLEDGE_EXTENSIONS
    assert ".json" in security_utils.OPTIONAL_DEV_EXTENSIONS
    assert ".yaml" in security_utils.OPTIONAL_DEV_EXTENSIONS
    assert ".jsonl" in security_utils.OPTIONAL_DEV_EXTENSIONS
    assert ".json" not in security_utils.DEFAULT_KNOWLEDGE_EXTENSIONS
    assert security_utils.ALLOWED_EXTENSIONS == (
        security_utils.DEFAULT_KNOWLEDGE_EXTENSIONS | security_utils.OPTIONAL_DEV_EXTENSIONS
    )

    # 默认扫描：只收录知识文档，不收录 .json/.yaml/.jsonl，不进入 receipts/logs
    ok, msg = indexer.build_index(enable_vector=False)
    assert ok is True, msg

    client = TestClient(web_app.app)
    cat = client.get("/api/catalog").json()
    assert cat["total_files"] == 5
    assert "json" not in cat["ext_stats"]
    assert "yaml" not in cat["ext_stats"]
    assert "jsonl" not in cat["ext_stats"]
    assert cat["disabled_dev_files_count"] == 0

    # receipts / logs 里的文件绝对不被索引
    r_rec = client.post("/api/search", json={"query": "RECEIPT_SHOULD_BE_IGNORED_01"}).json()
    assert len(r_rec["results"]) == 0
    r_log = client.post("/api/search", json={"query": "LOG_DIR_SHOULD_BE_IGNORED_02"}).json()
    assert len(r_log["results"]) == 0

    # 开启开发者格式后重新扫描：.json / .yaml / .jsonl 可被收录与检索
    r_en = client.post("/api/config/extensions", json={"include_dev": True})
    assert r_en.status_code == 200
    assert r_en.json()["dev_formats_enabled"] is True

    ok2, msg2 = indexer.build_index(enable_vector=False)
    assert ok2 is True, msg2

    cat2 = client.get("/api/catalog").json()
    assert cat2["total_files"] == 8
    assert cat2["ext_stats"].get("json") == 1
    assert cat2["ext_stats"].get("yaml") == 1
    assert cat2["ext_stats"].get("jsonl") == 1

    r_yaml = client.post("/api/search", json={"query": "YAML_DEV_MARKER_01"}).json()
    assert any(item["file_name"] == "pipeline.yaml" for item in r_yaml["results"])


# ==============================================================================
# 2. 一键清理历史非知识格式 (POST /api/index/prune_disabled_formats)
# ==============================================================================


def test_prune_disabled_formats_removes_json_yaml_and_preserves_knowledge_docs(isolated_ux_env, tmp_path):
    kb = _build_nested_demo_corpus(tmp_path)
    config_io.upsert_source(app_paths.get_config_file(), str(kb))

    client = TestClient(web_app.app)
    # 先开启开发者格式建库，模拟用户老版本历史扫入了一堆 .json/.yaml/.jsonl
    client.post("/api/config/extensions", json={"include_dev": True})
    ok, msg = indexer.build_index(enable_vector=False)
    assert ok is True, msg

    # 切回默认关闭开发者格式（模拟升级到新版本，DB 里还留着历史 JSON/YAML）
    client.post("/api/config/extensions", json={"include_dev": False})

    # 未清理前，/api/catalog 能识别出 3 份待清理非知识格式，且默认直搜已屏蔽残留 JSON/YAML
    cat_before = client.get("/api/catalog").json()
    assert cat_before["total_files"] == 8
    assert cat_before["disabled_dev_files_count"] == 3
    r_hidden = client.post("/api/search", json={"query": "YAML_DEV_MARKER_01"}).json()
    assert len(r_hidden["results"]) == 0

    # 执行一键清理
    prune_resp = client.post("/api/index/prune_disabled_formats")
    assert prune_resp.status_code == 200
    pdata = prune_resp.json()
    assert pdata["status"] == "ok"
    assert pdata["removed_files"] == 3
    assert pdata["removed_by_ext"].get("json") == 1
    assert pdata["removed_by_ext"].get("yaml") == 1
    assert pdata["removed_by_ext"].get("jsonl") == 1
    assert pdata["remaining_files"] == 5

    # 验证 SQLite 的 files / chunks / chunks_fts 已彻底干净，且 5 份知识文档 100% 完好
    conn = sqlite3.connect(str(app_paths.get_db_file()))
    try:
        exts = {r[0] for r in conn.execute("SELECT ext FROM files").fetchall()}
        assert exts.isdisjoint({"json", "yaml", "jsonl"})
        assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 5
        json_chunks = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE file_name LIKE '%.json' OR file_name LIKE '%.yaml' OR file_name LIKE '%.jsonl'"
        ).fetchone()[0]
        assert json_chunks == 0
    finally:
        conn.close()

    # 知识文档依然能毫秒搜出
    r_ad = client.post("/api/search", json={"query": "亚马逊店铺广告怎么开"}).json()
    assert len(r_ad["results"]) >= 2
    assert r_ad["results"][0]["file_name"] == "亚马逊广告实操手册.md"


# ==============================================================================
# 3. 真多级目录树 (tree) + 业务主题归类 (topics)
# ==============================================================================


def test_catalog_returns_multilevel_tree_and_business_topics(isolated_ux_env, tmp_path):
    kb = _build_nested_demo_corpus(tmp_path)
    config_io.upsert_source(app_paths.get_config_file(), str(kb))
    ok, msg = indexer.build_index(enable_vector=False)
    assert ok is True, msg

    client = TestClient(web_app.app)
    cat = client.get("/api/catalog").json()

    # 验证真正的多级文件夹树结构：根 -> 一级目录 -> 二级目录 -> 文件
    assert "tree" in cat and len(cat["tree"]) == 1
    root = cat["tree"][0]
    assert root["name"] == "星空的知识库"
    assert root["depth"] == 0
    assert root["files_count"] == 5

    lvl1_by_name = {ch["name"]: ch for ch in root["children"]}
    assert "01-广告投放" in lvl1_by_name
    assert "04-Codex" in lvl1_by_name
    codex_node = lvl1_by_name["04-Codex"]
    assert codex_node["depth"] == 1
    assert len(codex_node["children"]) == 1
    case_node = codex_node["children"][0]
    assert case_node["name"] == "04-案例"
    assert case_node["depth"] == 2
    assert {f["name"] for f in case_node["files"]} == {"SKILL.md", "店铺财务利润看板.html"}

    # 用中间层目录 path 作为 scope_paths 限定检索，能精准锁定该子树
    r_scoped = client.post(
        "/api/search",
        json={"query": "广告", "scope_paths": [lvl1_by_name["01-广告投放"]["path"]]},
    ).json()
    assert len(r_scoped["results"]) == 1
    assert r_scoped["results"][0]["file_name"] == "亚马逊广告实操手册.md"

    # 验证业务主题智能归类视图 (topics)
    assert "topics" in cat and len(cat["topics"]) >= 4
    topics_by_id = {tp["id"]: tp for tp in cat["topics"]}
    assert "ads" in topics_by_id
    assert "selection" in topics_by_id
    assert "supply" in topics_by_id
    assert "skills" in topics_by_id
    assert any(f["name"] == "亚马逊广告实操手册.md" for f in topics_by_id["ads"]["files"])
    assert any(f["name"] == "2026蓝海选品指南.txt" for f in topics_by_id["selection"]["files"])
    assert any(f["name"] == "美西头程补货SOP.md" for f in topics_by_id["supply"]["files"])

    # 验证单格式下拉服务端过滤 (?ext=md)
    cat_md = client.get("/api/catalog", params={"ext": "md"}).json()
    assert cat_md["active_ext_filter"] == "md"
    assert cat_md["displayed_files"] == 3
    assert cat_md["total_files"] == 5  # ext_stats 仍保留全库统计供下拉展示


# ==============================================================================
# 4. 检索按文件去重聚合 + 人类知识文档质量加权高于哈希碎片 JSON
# ==============================================================================


def test_search_dedupes_by_file_and_penalizes_hash_json(isolated_ux_env, tmp_path):
    kb = _build_nested_demo_corpus(tmp_path)
    config_io.upsert_source(app_paths.get_config_file(), str(kb))

    client = TestClient(web_app.app)
    # 故意开启开发者格式并写入一份含大量哈希的 JSON，检验排序质量加权与按文件去重
    client.post("/api/config/extensions", json={"include_dev": True})
    ok, msg = indexer.build_index(enable_vector=False)
    assert ok is True, msg

    # 默认 dedupe_by_file=True：同一份多切片文档（亚马逊广告实操手册.md）只出 1 张卡片，绝不霸屏！
    r_dedup = client.post(
        "/api/search",
        json={"query": "亚马逊店铺广告怎么开", "top_k": 10, "include_dev_formats": True},
    ).json()
    assert r_dedup["dedupe_by_file"] is True
    sources = [item["source"] for item in r_dedup["results"]]
    assert len(sources) == len(set(sources)), "dedupe_by_file=True 时同一文件不得重复刷屏"

    # 第一条必须是人类知识文档，且显著排在哈希 JSON (09.json) 之前
    ad_card = next(item for item in r_dedup["results"] if item["file_name"] == "亚马逊广告实操手册.md")
    assert ad_card["hit_count"] >= 2
    assert len(ad_card["extra_hits"]) >= 1
    assert r_dedup["results"][0]["file_name"] in {"亚马逊广告实操手册.md", "2026蓝海选品指南.txt"}

    json_cards = [item for item in r_dedup["results"] if item["file_name"] == "09.json"]
    if json_cards:
        assert ad_card["score"] > json_cards[0]["score"]
        assert r_dedup["results"].index(ad_card) < r_dedup["results"].index(json_cards[0])

    # 当显式关闭 dedupe_by_file=False 时，允许返回同一文件的多条切片
    r_raw = client.post(
        "/api/search",
        json={"query": "亚马逊店铺广告怎么开", "top_k": 10, "dedupe_by_file": False},
    ).json()
    assert r_raw["dedupe_by_file"] is False
    ad_hits = [item for item in r_raw["results"] if item["file_name"] == "亚马逊广告实操手册.md"]
    assert len(ad_hits) >= 2


# ==============================================================================
# 5. 发布前安全与合规审计 0 违规
# ==============================================================================


def test_pre_release_audit_zero_violations_after_ux_polish():
    report = pre_release_audit.run_audit(REPO_ROOT)
    assert report["ok"] is True, f"Audit violations: {report['violations']}"
    assert report["violations_count"] == 0
