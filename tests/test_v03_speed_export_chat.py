"""星空本地知识大脑 v0.3.0 专项自动化测试 (tests/test_v03_speed_export_chat.py)。

覆盖验证：
1. 百万切片级 FTS5 检索提速逻辑：中文停用词过滤 + AND 精准交集优先 + 不足时安全回落去停用词 OR +
   大量含「如何」噪音文档下毫秒级精准命中且不降级 + prune_disabled_formats 自动 optimize FTS5 倒排段。
2. 搜索全选 18 篇文档场景：model_adapter.build_context_text 公平上下文预算分配与 ask_stream 解除 5 条截断。
3. 本机自由路径导出安全与落盘：GET /api/export/default_dirs、POST /api/export/pick_dir（不混入知识源）、
   POST /api/export/save_local 保存 .md/.html/.xlsx/.csv/.png、同名防覆盖 (_2)、拒绝写入系统关键目录、
   以及 /api/open_location 仅放行已保存导出目录并拦截越权路径。
4. 报告深度模式（deep 深度扩散 vs strict 严格忠实原文）System Prompt 切换与无“无法点击跳转”废话规范。
5. /api/ask_stream 多轮连续对话 history 真正传入模型 messages、遵守字符预算裁剪与 strict_offline 护栏。
6. 版本号 v0.3.0 与 scripts/pre_release_audit.py 0 违规。
"""
from __future__ import annotations

import base64
import io
import json
import sqlite3
import sys
import time
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app_paths
import config_io
import indexer
import model_adapter
import security_utils
import updater
import vector_engine
import web_app
from scripts import pre_release_audit


@pytest.fixture()
def isolated_v03_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STARSKY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STARSKY_HOME", str(REPO_ROOT))

    # 重置服务端与导出安全缓存
    web_app._CATALOG_CACHE["key"] = None
    web_app._CATALOG_CACHE["data"] = None
    web_app._SYS_SOURCE_CACHE["key"] = None
    web_app._SYS_SOURCE_CACHE["counts"] = {}
    web_app.engine._stats_cache = None
    web_app.engine.documents = []
    web_app.engine.vectors = None
    web_app.engine._last_loaded_dir = ""
    security_utils._EXPORT_ALLOWED_DIRS.clear()

    app_paths.ensure_config_exists()
    yield data_dir
    security_utils._EXPORT_ALLOWED_DIRS.clear()


def _make_valid_png_base64() -> str:
    img = Image.new("RGB", (64, 32), color=(47, 91, 234))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _insert_bulk_fts_docs(db_path: Path, noise_count: int = 600, exact_count: int = 8) -> None:
    """直接向 SQLite brain.db 写入大量含「如何」噪音文档与精准命中文档，验证两段式 AND 优先查询。"""
    conn = indexer.init_sqlite_db(db_path)
    now = time.time()
    try:
        with conn:
            for i in range(noise_count):
                fp = f"/mock/kb/noise/noise_{i:04d}.md"
                fn = f"noise_{i:04d}.md"
                if i % 3 == 0:
                    content = f"第 {i} 篇日常笔记：请问如何提升团队会议效率？如何安排周报和日程？这个应该怎么进行？"
                elif i % 3 == 1:
                    content = f"第 {i} 篇跨境随笔：亚马逊账号注册后如何准备营业执照和信用卡验证资料？"
                else:
                    content = f"第 {i} 篇货盘杂谈：淘宝国内货盘如何做日常选品清库存？怎么处理滞销 SKU？"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO files
                    (file_path, file_name, category, ext, mtime, size, sha256, chunk_count, status, warning, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'indexed', '', ?)
                    """,
                    (fp, fn, "噪音库", "md", now, len(content), f"sha_{i}", 1, now),
                )
                cur = conn.execute(
                    """
                    INSERT INTO chunks (file_path, file_name, category, location, chunk_index, content)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (fp, fn, "噪音库", "正文", 0, content),
                )
                cid = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO chunks_fts (rowid, search_tokens, file_name, category, location)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (cid, indexer.tokenize_for_fts(f"{fn} 正文 {content}"), fn, "噪音库", "正文"),
                )

            for j in range(exact_count):
                fp = f"/mock/kb/exact/亚马逊选品实战_{j + 1}.md"
                fn = f"亚马逊选品实战_{j + 1}.md"
                content = (
                    f"【亚马逊选品SOP #{j + 1}】亚马逊选品核心指标：月搜索量大于 15000，头部集中度 CR3 低于 45%，"
                    f"新品期毛利率控制在 32% 以上，结合蓝海词库与退货痛点切入差异化卖点。"
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO files
                    (file_path, file_name, category, ext, mtime, size, sha256, chunk_count, status, warning, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'indexed', '', ?)
                    """,
                    (fp, fn, "选品实战", "md", now, len(content), f"exact_{j}", 1, now),
                )
                cur = conn.execute(
                    """
                    INSERT INTO chunks (file_path, file_name, category, location, chunk_index, content)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (fp, fn, "选品实战", "核心章节", 0, content),
                )
                cid = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO chunks_fts (rowid, search_tokens, file_name, category, location)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (cid, indexer.tokenize_for_fts(f"{fn} 核心章节 {content}"), fn, "选品实战", "核心章节"),
                )
    finally:
        conn.close()


def test_fts5_stopword_filtering_and_and_first_strategy(isolated_v03_env):
    """验证停用词过滤 + AND 优先倒排交集：大量含「如何」噪音下「亚马逊如何选品」毫秒级精准命中且不降级。"""
    plan = vector_engine._build_fts_match_plan("亚马逊如何选品")
    assert plan["core_tokens"] == ["亚马", "马逊", "选品"]
    assert plan["and_expr"] == '"亚马" AND "马逊" AND "选品"'
    assert "如何" not in plan["and_expr"]
    assert "如何" not in plan["or_expr"]

    db_path = app_paths.get_db_file()
    _insert_bulk_fts_docs(db_path, noise_count=600, exact_count=8)

    res = web_app.engine.search_local("亚马逊如何选品", top_k=6, dedupe_by_file=True)
    assert res["fts_strategy"] == "fts_and", f"应走 AND 精准交集而不降级，实际: {res['fts_strategy']}"
    assert len(res["results"]) == 6
    assert res["search_ms"] < 250.0
    for item in res["results"]:
        assert item["file_name"].startswith("亚马逊选品实战_")
        assert "亚马逊" in item["content"] and "选品" in item["content"]

    # 验证当 AND 无交集时，自动回落至去停用词后的实词 OR（绝不把「如何」带入 OR）
    res_fallback = web_app.engine.search_local("亚马逊如何宇宙飞船选品", top_k=5, dedupe_by_file=True)
    assert res_fallback["fts_strategy"] in {"fts_or", "fts_and_or"}
    assert len(res_fallback["results"]) >= 1
    assert any("亚马逊" in r["content"] or "选品" in r["content"] for r in res_fallback["results"])


def test_prune_disabled_formats_runs_fts5_optimize(isolated_v03_env, tmp_path):
    """清理历史非知识格式 JSON/YAML 后自动执行 FTS5 optimize 合并倒排段。"""
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "选品手册.md").write_text("亚马逊选品策略与毛利测算完整指南。", encoding="utf-8")
    (kb / "noise.json").write_text('{"id": "abc", "status": "ok"}', encoding="utf-8")
    config_io.upsert_source(app_paths.get_config_file(), str(kb))
    config_io.save_enabled_extensions(app_paths.get_config_file(), include_dev=True)

    ok, _ = indexer.build_index()
    assert ok

    config_io.save_enabled_extensions(app_paths.get_config_file(), include_dev=False)
    prune_res = indexer.prune_disabled_formats()
    assert prune_res["removed_files"] == 1
    assert prune_res["remaining_files"] == 1
    assert prune_res["fts_optimized"] is True


def test_select_all_18_docs_context_budget_allocation(isolated_v03_env, monkeypatch):
    """全选 18 篇命中文档时，后端不再死卡 5 条，而是按预算公平分配并把 18 篇全部送入模型上下文。"""
    chunks_18 = [
        {
            "file_name": f"选品报告_{i:02d}.md",
            "category": "选品库",
            "source": f"/mock/docs/选品报告_{i:02d}.md",
            "location": f"第 {i} 章",
            "score": round(0.98 - i * 0.01, 2),
            "content": f"文档{i:02d}核心洞察：亚马逊选品第{i}维度指标分析。" + ("详细数据支撑说明" * 80),
        }
        for i in range(1, 19)
    ]

    # 1. 直接验证 build_context_text 公平分配
    ctx = model_adapter.build_context_text(chunks_18, max_context_chars=12000)
    for i in range(1, 19):
        assert f"[{i}] 文件：选品报告_{i:02d}.md" in ctx
        assert f"文档{i:02d}核心洞察" in ctx

    # 2. 验证 ask_stream 真正保留全部 18 条 citations 并写入模型 messages
    captured_messages = []

    def fake_stream_chat(settings, messages, temperature=0.3, client=None):
        captured_messages.extend(messages)
        yield {"type": "token", "content": "综合 18 篇文档的深度方案 [1][18]"}
        yield {"type": "done"}

    monkeypatch.setattr(model_adapter, "stream_chat", fake_stream_chat)

    events = [
        json.loads(line)
        for line in web_app.engine.ask_stream(
            query="综合全部选品报告输出方案",
            selected_chunks=chunks_18,
            depth_mode="deep",
        )
        if line.strip()
    ]
    meta = next(e for e in events if e["type"] == "meta")
    assert len(meta["citations"]) == 18
    assert meta["depth_mode"] == "deep"

    user_msg = captured_messages[-1]["content"]
    assert "[1] 文件：选品报告_01.md" in user_msg
    assert "[18] 文件：选品报告_18.md" in user_msg
    assert "共 18 篇" in user_msg


def test_export_save_local_all_formats_collision_and_security(isolated_v03_env, tmp_path, monkeypatch):
    """验证本机导出目录接口：快捷目录、原生选目录不污染知识源、5 格式真落盘、同名 _2 防覆盖与系统目录安全拦截。"""
    client = TestClient(web_app.app)
    out_dir = tmp_path / "my_exports"
    out_dir.mkdir()

    # 1. GET /api/export/default_dirs
    r_dirs = client.get("/api/export/default_dirs")
    assert r_dirs.status_code == 200
    d_json = r_dirs.json()
    assert d_json["ok"] is True
    assert d_json["default_dir"]
    assert isinstance(d_json["dirs"], list) and len(d_json["dirs"]) >= 1

    # 2. POST /api/export/pick_dir 绝不混入 KNOWLEDGE_SOURCES
    before_sources = config_io.list_sources(app_paths.get_config_file())
    monkeypatch.setattr(
        security_utils,
        "pick_folder_native",
        lambda prompt="": (True, str(out_dir), "已选择文件夹"),
    )
    r_pick = client.post("/api/export/pick_dir")
    assert r_pick.status_code == 200
    assert r_pick.json()["ok"] is True
    assert Path(r_pick.json()["path"]).resolve() == out_dir.resolve()
    assert config_io.list_sources(app_paths.get_config_file()) == before_sources

    base_payload = {
        "kind": "qa",
        "title": "亚马逊选品深度方案",
        "query": "亚马逊如何选品",
        "answer": "**核心结论：**先筛选高利润蓝海细分 [1]。",
        "citations": [
            {
                "file_name": "选品手册.md",
                "category": "选品",
                "location": "第1节",
                "score": 0.95,
                "source": "/mock/选品手册.md",
                "content": "月搜索量与毛利率参考阈值。",
            }
        ],
    }

    # 3. 真实保存 md / html / xlsx / csv / png 到指定目录
    for fmt in ("md", "html", "xlsx", "csv", "png"):
        req_body = {"format": fmt, "target_dir": str(out_dir), "payload": base_payload}
        if fmt == "png":
            req_body["png_base64"] = _make_valid_png_base64()
        resp = client.post("/api/export/save_local", json=req_body)
        assert resp.status_code == 200, f"{fmt} failed: {resp.text}"
        data = resp.json()
        assert data["ok"] is True
        saved_p = Path(data["saved_path"])
        assert saved_p.exists() and saved_p.is_file()
        assert saved_p.parent.resolve() == out_dir.resolve()
        assert saved_p.suffix == f".{fmt}"

        raw = saved_p.read_bytes()
        if fmt == "md":
            assert "# 亚马逊选品深度方案" in raw.decode("utf-8")
        elif fmt == "html":
            assert "<!DOCTYPE html>" in raw.decode("utf-8")
        elif fmt == "csv":
            assert raw.startswith(b"\xef\xbb\xbf")
        elif fmt == "xlsx":
            wb = openpyxl.load_workbook(saved_p)
            assert wb.active.max_row >= 2
            wb.close()
        elif fmt == "png":
            assert raw.startswith(b"\x89PNG\r\n\x1a\n")

    # 4. 同名防覆盖：再次保存 md 自动重命名为 _2.md 且保留第一份
    r_dup = client.post(
        "/api/export/save_local",
        json={"format": "md", "target_dir": str(out_dir), "payload": base_payload},
    )
    assert r_dup.status_code == 200
    dup_data = r_dup.json()
    assert dup_data["filename"].endswith("_2.md")
    assert Path(dup_data["saved_path"]).exists()
    assert (out_dir / "亚马逊选品深度方案.md").exists()

    # 5. 安全拦截：拒绝写入系统关键目录
    for forbidden_dir in (
        r"C:\Windows",
        r"C:\Windows\System32",
        r"C:\Program Files",
        "/System",
        "/System/Library",
        "/etc",
        "/",
    ):
        r_blk = client.post(
            "/api/export/save_local",
            json={"format": "md", "target_dir": forbidden_dir, "payload": base_payload},
        )
        assert r_blk.status_code == 403, f"应拦截系统路径 {forbidden_dir}，实际 {r_blk.status_code}"
        assert r_blk.json()["ok"] is False

    # 6. /api/open_location 允许刚刚保存成功的导出文件，同时仍拦截无关未授权路径
    opened_paths = []
    monkeypatch.setattr(
        security_utils,
        "open_file_location",
        lambda p: (opened_paths.append(str(p)) or True, "ok"),
    )
    r_open_ok = client.post("/api/open_location", json={"path": dup_data["saved_path"]})
    assert r_open_ok.status_code == 200
    assert len(opened_paths) == 1

    unrelated = tmp_path / "unrelated_secret" / "private.txt"
    unrelated.parent.mkdir()
    unrelated.write_text("secret", encoding="utf-8")
    r_open_blk = client.post("/api/open_location", json={"path": str(unrelated)})
    assert r_open_blk.status_code == 403


def test_depth_mode_system_prompt_and_no_rigid_boilerplate(isolated_v03_env):
    """验证 deep 深度扩散模式与 strict 严格忠实原文模式的 System Prompt 切换及禁止输出僵硬套话。"""
    settings = {"prompt_preset": "general", "custom_system_prompt": ""}

    deep_prompt = model_adapter.get_effective_system_prompt(settings, compact=False, depth_mode="deep")
    assert "深度扩散方案" in deep_prompt
    assert "AI 延伸补充" in deep_prompt
    assert "方法论" in deep_prompt
    assert "SOP" in deep_prompt
    assert "严禁" in deep_prompt and "无法点击跳转" in deep_prompt

    strict_prompt = model_adapter.get_effective_system_prompt(settings, compact=False, depth_mode="strict")
    assert "严格忠实原文" in strict_prompt
    assert "零外部延伸" in strict_prompt
    assert "无法点击跳转" in strict_prompt
    assert "深度扩散方案" not in strict_prompt


def test_multi_turn_history_streaming_trimming_and_strict_offline_guard(isolated_v03_env, monkeypatch):
    """验证 /api/ask_stream 多轮 history 真正送入模型 messages、遵守字符预算裁剪与 strict_offline 硬拦截。"""
    client = TestClient(web_app.app)

    # 1. 验证 _normalize_chat_history 最多保留最近 8 轮并遵守字符上限
    long_history = []
    for i in range(1, 13):
        long_history.append({"role": "user", "content": f"第{i}轮提问：细化模块 {i}"})
        long_history.append({"role": "assistant", "content": f"第{i}轮方案：" + ("内容" * 400)})
    trimmed = vector_engine._normalize_chat_history(long_history, max_turns=8, max_total_chars=3000)
    assert len(trimmed) <= 16
    assert sum(len(m["content"]) for m in trimmed) <= 3000
    # 最新一轮必须保留在末尾
    assert "第12轮方案" in trimmed[-1]["content"]

    # 2. 验证 /api/ask_stream 真正把 history 放入 messages 并保持顺序
    captured_calls = []

    def fake_stream_chat(settings, messages, temperature=0.3, client=None):
        captured_calls.append({"settings": settings, "messages": messages})
        yield {"type": "token", "content": "已按你的追问扩写第二部分并补充对比表 [1]。"}
        yield {"type": "done"}

    monkeypatch.setattr(model_adapter, "stream_chat", fake_stream_chat)

    history_payload = [
        {"role": "user", "content": "亚马逊如何选品？"},
        {"role": "assistant", "content": "1. 市场需求评估 [1]\n2. 利润与风险测算"},
    ]
    selected = [
        {
            "file_name": "选品手册.md",
            "category": "选品",
            "source": "/mock/选品手册.md",
            "location": "第2章",
            "content": "新品期毛利率建议高于 30%，头程物流占比控制在 12% 以内。",
        }
    ]
    resp = client.post(
        "/api/ask_stream",
        json={
            "query": "把第二部分扩写更细，并加一张指标对比表",
            "depth_mode": "deep",
            "history": history_payload,
            "selected_chunks": selected,
        },
    )
    assert resp.status_code == 200
    events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
    meta = next(e for e in events if e["type"] == "meta")
    assert meta["depth_mode"] == "deep"
    assert meta["history_messages"] == 2

    assert len(captured_calls) == 1
    msgs = captured_calls[0]["messages"]
    assert msgs[0]["role"] == "system"
    assert msgs[1] == {"role": "user", "content": "亚马逊如何选品？"}
    assert msgs[2]["role"] == "assistant" and "利润与风险测算" in msgs[2]["content"]
    assert msgs[3]["role"] == "user" and "把第二部分扩写更细" in msgs[3]["content"]

    # 3. 恢复真实 stream_chat，验证多轮追问下 strict_offline 依然硬拦截云端外发
    monkeypatch.undo()
    model_adapter.save_model_settings(
        {
            "mode": "cloud_cn",
            "provider": "deepseek",
            "api_base": "https://api.deepseek.com/v1",
            "api_key": "sk-synthetic-demo-key-0000000000000000",
            "model_name": "deepseek-chat",
            "strict_offline": True,
        },
        cfg_path=app_paths.get_config_file(),
    )
    r_blocked = client.post(
        "/api/ask_stream",
        json={
            "query": "继续追问扩写",
            "depth_mode": "deep",
            "history": history_payload,
            "selected_chunks": selected,
        },
    )
    assert r_blocked.status_code == 200
    blk_events = [json.loads(line) for line in r_blocked.text.splitlines() if line.strip()]
    err_ev = next((e for e in blk_events if e.get("type") == "error"), None)
    assert err_ev is not None
    assert "严格离线" in err_ev["message"] or "离线" in err_ev["message"]


def test_version_v030_and_pre_release_audit_zero_violations():
    """验证版本号不低于 0.3.0 且发布前安全审计 0 违规。"""
    ver_parts = tuple(int(p) for p in updater.APP_VERSION.split(".")[:3])
    assert ver_parts >= (0, 3, 0), f"Unexpected version: {updater.APP_VERSION}"
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{updater.APP_VERSION}"' in pyproject_text
    changelog_text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "[v0.3.0]" in changelog_text

    audit = pre_release_audit.run_audit(REPO_ROOT)
    assert audit["ok"] is True, f"发布前安全审计存在违规: {audit['violations']}"
    assert len(audit["violations"]) == 0
