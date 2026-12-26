"""星空本地知识大脑 · P2-A（便签 SQLite 归类持久化、查找历史、UI 增强）与 P2-B（XMind/PPTX/HTML/JSON 全格式解析）测试套件。"""
from __future__ import annotations

import importlib.metadata as md
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app_paths
import config_io
import indexer
import notes_store
import web_app
from tests.build_fixtures import FIXTURES_DIR, build_all

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def ensure_p2_fixtures():
    build_all(force=False)
    assert (FIXTURES_DIR / "folder_tech" / "product_mindmap.xmind").exists()
    assert (FIXTURES_DIR / "folder_tech" / "legacy_mindmap.xmind").exists()
    assert (FIXTURES_DIR / "folder_ops" / "launch_deck.pptx").exists()
    assert (FIXTURES_DIR / "folder_tech" / "guide_snapshot.html").exists()
    assert (FIXTURES_DIR / "folder_tech" / "config_catalog.json").exists()


@pytest.fixture()
def isolated_p2_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "p2_user_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STARSKY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STARSKY_DISABLE_SHUTDOWN", "1")
    app_paths.ensure_config_exists()
    web_app.engine.documents = []
    web_app.engine.vectors = None
    web_app.engine._last_loaded_dir = ""
    return data_dir


# ==============================================================================
# 1. P2-B 依赖许可与零 AGPL 合规核查
# ==============================================================================


def test_python_pptx_mit_license_and_zero_agpl():
    dist = md.distribution("python-pptx")
    lic = (dist.metadata.get("License-Expression") or dist.metadata.get("License") or "").upper()
    assert "MIT" in lic

    licenses_doc = (REPO_ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    assert "python-pptx" in licenses_doc
    assert "MIT" in licenses_doc

    lock_text = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8").lower()
    assert "python-pptx" in lock_text
    assert "pymupdf" not in lock_text
    assert 'name = "fitz"' not in lock_text


# ==============================================================================
# 2. P2-B 解析引擎：XMind（新版 JSON + 老版 XML + ZIP 防护）/ PPTX / HTML / JSON
# ==============================================================================


def test_extract_modern_xmind_hierarchy_sheets_and_notes():
    xmind_path = FIXTURES_DIR / "folder_tech" / "product_mindmap.xmind"
    doc = indexer.extract_document(str(xmind_path))
    locs = [s.location for s in doc.segments]
    assert "画布: 新品推广导图" in locs
    assert "画布: 合规检查清单" in locs

    sheet1 = [s for s in doc.segments if s.location == "画布: 新品推广导图"][0]
    assert "核心策略 > 广告投放 > 否定词规则" in sheet1.text
    assert "点击超过15次无转化" in sheet1.text
    assert "[标签: 重点, P0]" in sheet1.text

    sheet2 = [s for s in doc.segments if s.location == "画布: 合规检查清单"][0]
    assert "风控边界 > 本地数据零出境" in sheet2.text


def test_extract_legacy_xmind_xml_compat():
    legacy_path = FIXTURES_DIR / "folder_tech" / "legacy_mindmap.xmind"
    doc = indexer.extract_document(str(legacy_path))
    assert len(doc.segments) == 1
    assert doc.segments[0].location == "画布: 老版架构画布"
    assert "供应链复盘 > 海运时效监控" in doc.segments[0].text
    assert "美西慢船备货安全冗余按25天计算" in doc.segments[0].text


def test_xmind_zip_oversize_guard(tmp_path, monkeypatch):
    bad_xmind = tmp_path / "oversize.xmind"
    with zipfile.ZipFile(bad_xmind, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.json", "A" * 4096)
    monkeypatch.setattr(indexer, "MAX_ZIP_ENTRY_BYTES", 512)
    doc = indexer.extract_document(str(bad_xmind))
    assert doc.segments == []
    assert "解析失败" in doc.warning or "过大" in doc.warning


def test_extract_pptx_slides_tables_and_speaker_notes():
    pptx_path = FIXTURES_DIR / "folder_ops" / "launch_deck.pptx"
    doc = indexer.extract_document(str(pptx_path))
    assert doc.page_count == 2
    locs = [s.location for s in doc.segments]
    assert locs == ["第 1 页幻灯片", "第 2 页幻灯片"]

    s1 = doc.segments[0].text
    assert "春季新品发布复盘" in s1
    assert "14.2%" in s1
    assert "[演讲者备注]" in s1 and "脱敏" in s1

    s2 = doc.segments[1].text
    assert "站内精准词 | $12,000 | 3.8" in s2
    assert "站外达人测评需在发布前两周锁定档期" in s2


def test_extract_html_strips_script_and_style_and_extract_json():
    html_path = FIXTURES_DIR / "folder_tech" / "guide_snapshot.html"
    hdoc = indexer.extract_document(str(html_path))
    assert len(hdoc.segments) == 1
    assert hdoc.segments[0].location == "网页: 离线运营手册快照"
    assert "AQL 2.5 抽检标准" in hdoc.segments[0].text
    assert "should_not_be_indexed" not in hdoc.segments[0].text
    assert "hidden-noise" not in hdoc.segments[0].text

    json_path = FIXTURES_DIR / "folder_tech" / "config_catalog.json"
    jdoc = indexer.extract_document(str(json_path))
    assert len(jdoc.segments) == 1
    assert jdoc.segments[0].location == "JSON 结构文档"
    assert "WH-LAX-01" in jdoc.segments[0].text
    assert "美西洛杉矶" in jdoc.segments[0].text


def test_full_format_indexing_and_local_search_locations(isolated_p2_env):
    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))
    ok, msg = indexer.build_index(enable_vector=False)
    assert ok is True, msg

    client = TestClient(web_app.app)

    # 1. XMind 新版检索定位到画布
    r_xm = client.post("/api/search", json={"query": "否定词规则"}).json()
    assert any(x["file_name"] == "product_mindmap.xmind" and x["location"] == "画布: 新品推广导图" for x in r_xm["results"])

    # 2. XMind 老版 XML 检索定位到画布
    r_xml = client.post("/api/search", json={"query": "美西慢船备货"}).json()
    assert any(x["file_name"] == "legacy_mindmap.xmind" and x["location"] == "画布: 老版架构画布" for x in r_xml["results"])

    # 3. PPTX 演讲者备注与表格检索定位到具体幻灯片页码
    r_ppt = client.post("/api/search", json={"query": "站外达人测评需在发布前两周锁定档期"}).json()
    assert any(x["file_name"] == "launch_deck.pptx" and x["location"] == "第 2 页幻灯片" for x in r_ppt["results"])

    # 4. HTML 去噪后正文可搜，script 噪音不可搜
    r_html_ok = client.post("/api/search", json={"query": "AQL 2.5 抽检标准"}).json()
    assert any(x["file_name"] == "guide_snapshot.html" and x["location"] == "网页: 离线运营手册快照" for x in r_html_ok["results"])

    r_html_noise = client.post("/api/search", json={"query": "should_not_be_indexed"}).json()
    assert len(r_html_noise["results"]) == 0

    # 5. 默认关闭开发者格式时不扫入 .json；主动开启开发者格式并重新建库后，JSON 结构文档可搜
    r_json_default = client.post("/api/search", json={"query": "WH-LAX-01"}).json()
    assert not any(x["file_name"] == "config_catalog.json" for x in r_json_default["results"])

    r_ext = client.post("/api/config/extensions", json={"include_dev": True})
    assert r_ext.status_code == 200 and r_ext.json()["dev_formats_enabled"] is True
    ok2, msg2 = indexer.build_index(enable_vector=False)
    assert ok2 is True, msg2

    r_json = client.post("/api/search", json={"query": "WH-LAX-01"}).json()
    assert any(x["file_name"] == "config_catalog.json" for x in r_json["results"])


# ==============================================================================
# 3. P2-A 便签条 SQLite CRUD、分类/标签/关键词筛选与重启持久化
# ==============================================================================


def test_sticky_notes_sqlite_crud_categories_and_persistence(isolated_p2_env):
    client = TestClient(web_app.app)
    db_file = app_paths.get_workspace_db_file()

    # 创建不同分类与色标的便签
    r1 = client.post(
        "/api/notes",
        json={
            "title": "广告否词节奏",
            "content": "点击超过15次无转化及时精准否定",
            "category": "运营思路",
            "tags": ["广告", "复盘"],
            "color": "amber",
            "pinned": True,
            "source_ref": {"file_name": "product_mindmap.xmind", "location": "画布: 新品推广导图", "source": "/tmp/a.xmind"},
        },
    )
    assert r1.status_code == 200
    n1 = r1.json()["note"]
    assert n1["category"] == "运营思路"
    assert n1["pinned"] is True
    assert db_file.exists()

    r2 = client.post(
        "/api/notes",
        json={
            "title": "包装质检标准",
            "content": "AQL 2.5 抽检，干燥剂 >= 10g",
            "category": "选品摘录",
            "tags": ["质检"],
            "color": "sky",
        },
    )
    assert r2.status_code == 200
    n2 = r2.json()["note"]

    # 分类统计接口
    cats = client.get("/api/notes/categories").json()
    assert cats["total"] == 2
    cat_names = {c["name"] for c in cats["categories"]}
    assert {"运营思路", "选品摘录"}.issubset(cat_names)

    # 按分类 / 标签 / 关键词筛选
    by_cat = client.get("/api/notes", params={"category": "运营思路"}).json()["notes"]
    assert len(by_cat) == 1 and by_cat[0]["id"] == n1["id"]

    by_tag = client.get("/api/notes", params={"tag": "质检"}).json()["notes"]
    assert len(by_tag) == 1 and by_tag[0]["id"] == n2["id"]

    by_q = client.get("/api/notes", params={"q": "干燥剂"}).json()["notes"]
    assert len(by_q) == 1 and by_q[0]["id"] == n2["id"]

    # 编辑改分类与色标
    upd = client.put(
        f"/api/notes/{n2['id']}",
        json={"category": "运营思路", "color": "sage", "title": "包装与质检标准(已更新)"},
    )
    assert upd.status_code == 200
    assert upd.json()["note"]["category"] == "运营思路"
    assert upd.json()["note"]["color"] == "sage"

    # 模拟重启（新建独立连接直接读取同一 SQLite 数据库）验证持久化无丢失
    reloaded = notes_store.list_notes(category="运营思路", db_path=db_file)
    assert len(reloaded) == 2
    assert reloaded[0]["pinned"] is True

    # 删除单条
    assert client.delete(f"/api/notes/{n1['id']}").status_code == 200
    assert len(client.get("/api/notes").json()["notes"]) == 1


# ==============================================================================
# 4. P2-A 查找历史自动入库、收藏归类、单条删除与保留收藏清空
# ==============================================================================


def test_search_history_auto_record_star_and_clear(isolated_p2_env):
    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok is True

    client = TestClient(web_app.app)
    client.post("/api/search", json={"query": "否定词规则"})
    client.post("/api/search", json={"query": "AQL 2.5"})

    hist_resp = client.get("/api/search/history").json()
    items = hist_resp["history"]
    assert len(items) == 2
    queries = [it["query"] for it in items]
    assert "否定词规则" in queries and "AQL 2.5" in queries

    # 收藏并归类其中一条
    target = [it for it in items if it["query"] == "否定词规则"][0]
    star_res = client.post(
        f"/api/search/history/{target['id']}/star",
        json={"starred": True, "category": "广告常用词"},
    )
    assert star_res.status_code == 200
    assert star_res.json()["item"]["starred"] is True
    assert star_res.json()["item"]["category"] == "广告常用词"

    # 仅看收藏筛选
    starred_only = client.get("/api/search/history", params={"starred": "1"}).json()["history"]
    assert len(starred_only) == 1 and starred_only[0]["id"] == target["id"]

    # 清空普通历史（保留收藏）
    clr_keep = client.delete("/api/search/history", params={"keep_starred": "true"})
    assert clr_keep.status_code == 200
    remaining = client.get("/api/search/history").json()["history"]
    assert len(remaining) == 1 and remaining[0]["id"] == target["id"]

    # 彻底清空
    clr_all = client.delete("/api/search/history")
    assert clr_all.status_code == 200
    assert client.get("/api/search/history").json()["history"] == []
