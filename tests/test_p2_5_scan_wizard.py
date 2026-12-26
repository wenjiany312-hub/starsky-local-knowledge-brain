"""星空本地知识大脑 · P2.5 安全全盘/常用区勾选向导、自定义排除规则、可取消扫描与千篇压测冒烟测试。"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import docx
import pytest
from fastapi.testclient import TestClient

import app_paths
import config_io
import indexer
import security_utils
import web_app
from scripts import pre_release_audit
from tests.build_fixtures import FIXTURES_DIR, build_all

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def ensure_fixtures():
    build_all(force=False)


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "user_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STARSKY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STARSKY_DISABLE_SHUTDOWN", "1")
    cfg = app_paths.ensure_config_exists()
    config_io.update_section(cfg, "SYSTEM", {"enable_vector": "false"})
    web_app._is_indexing = False
    web_app._scan_cancel_event.clear()
    web_app._last_scan_report = {}
    web_app._scan_progress = {"status": "idle", "percent": 0, "message": "就绪", "data": {}}
    web_app._scan_logs = []
    web_app.engine.documents = []
    web_app.engine.vectors = None
    web_app.engine._last_loaded_dir = ""
    return data_dir


# ==============================================================================
# 1. GET /api/sources/candidates 结构校验与严禁递归遍历安全红线
# ==============================================================================


def test_discover_roots_never_walks_and_filters_system_volumes(tmp_path, isolated_env, monkeypatch):
    fake_home = tmp_path / "fake_home"
    for name in ("Desktop", "Documents", "Downloads"):
        (fake_home / name).mkdir(parents=True, exist_ok=True)
        (fake_home / name / "nested_secret.txt").write_text("do not walk", encoding="utf-8")

    fake_vols = tmp_path / "fake_volumes"
    fake_vols.mkdir(parents=True, exist_ok=True)
    (fake_vols / "Macintosh HD").mkdir()
    (fake_vols / "Time Machine Backups").mkdir()
    (fake_vols / "Preboot").mkdir()
    (fake_vols / "WorkDataSSD").mkdir()
    (fake_vols / "WorkDataSSD" / "sub").mkdir()

    # 绝对红线：discover_roots 严禁调用 os.walk
    def _forbid_walk(*args, **kwargs):
        raise AssertionError("安全违规：discover_roots 严禁对未勾选目录执行 os.walk！")

    monkeypatch.setattr(os, "walk", _forbid_walk)

    # macOS 候选发现
    mac_res = security_utils.discover_roots(
        platform_name="darwin",
        home_dir=fake_home,
        volumes_dir=fake_vols,
        configured_sources=[str(fake_home / "Documents")],
    )
    assert mac_res["platform"] == "darwin"
    assert "绝不" in mac_res["safety_notice"]
    paths = [c["path"] for c in mac_res["candidates"]]
    names = [c["name"] for c in mac_res["candidates"]]
    assert str(fake_home / "Desktop") in paths
    assert str(fake_home / "Documents") in paths
    assert str(fake_home / "Downloads") in paths
    assert str(fake_vols / "WorkDataSSD") in paths
    # 屏蔽系统主盘与 Time Machine / Preboot
    assert not any("Macintosh HD" in p for p in paths)
    assert not any("Time Machine" in p for p in paths)
    assert not any("Preboot" in p for p in paths)
    assert any("外置卷" in n for n in names)

    docs_item = next(c for c in mac_res["candidates"] if c["path"] == str(fake_home / "Documents"))
    assert docs_item["exists"] is True
    assert docs_item["already_configured"] is True
    assert docs_item["safety_tip"]

    # Windows 候选发现（屏蔽 C:\ 并明确提示）
    win_res = security_utils.discover_roots(
        platform_name="win32",
        home_dir=fake_home,
        windows_drives=["C:\\", "D:\\", "E:\\"],
        configured_sources=[],
    )
    win_paths = [c["path"] for c in win_res["candidates"]]
    assert "D:\\" in win_paths
    assert "E:\\" in win_paths
    assert "C:\\" not in win_paths
    assert "C:\\" in win_res["system_root_warning"]


def test_api_sources_candidates_custom_injection_and_batch_add(tmp_path, isolated_env, monkeypatch):
    dir_a = tmp_path / "cand_alpha"
    dir_b = tmp_path / "cand_beta"
    dir_missing = tmp_path / "cand_nonexistent"
    dir_a.mkdir()
    dir_b.mkdir()

    def _forbid_walk(*args, **kwargs):
        raise AssertionError("GET /api/sources/candidates 严禁调用 os.walk！")

    monkeypatch.setattr(os, "walk", _forbid_walk)

    client = TestClient(web_app.app)
    custom_payload = json.dumps(
        [
            {"id": "a", "name": "工作资料区A", "path": str(dir_a), "category": "user_common"},
            {"id": "b", "name": "数据盘B", "path": str(dir_b), "category": "data_drive"},
            {"id": "m", "name": "不存在目录", "path": str(dir_missing), "category": "custom"},
        ]
    )
    resp = client.get("/api/sources/candidates", params={"custom_candidates": custom_payload})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["candidates"]) == 3
    assert body["default_ignored_dirs"]
    assert body["default_sensitive_keywords"]

    by_id = {c["id"]: c for c in body["candidates"]}
    assert by_id["a"]["exists"] is True
    assert by_id["b"]["exists"] is True
    assert by_id["m"]["exists"] is False
    assert by_id["a"]["safety_tip"]

    # 批量加入知识源
    batch_resp = client.post("/api/config/sources", json={"paths": [str(dir_a), str(dir_b), str(dir_missing)]})
    assert batch_resp.status_code == 200
    bdata = batch_resp.json()
    assert len(bdata["added"]) == 2
    assert len(bdata["rejected"]) == 1

    # 再次查询应显示 already_configured=True
    resp2 = client.get("/api/sources/candidates", params={"custom_candidates": custom_payload})
    by_id2 = {c["id"]: c for c in resp2.json()["candidates"]}
    assert by_id2["a"]["already_configured"] is True
    assert by_id2["b"]["already_configured"] is True


# ==============================================================================
# 2. 自定义排除规则与符号链接防死循环
# ==============================================================================


def test_custom_exclude_rules_and_symlink_loop_protection(tmp_path, isolated_env):
    root = tmp_path / "workspace_docs"
    root.mkdir()
    (root / "keep_valid.md").write_text("# 正常文档\n本地知识检索核心校验锚点 VALID_KEEP_ANCHOR。\n", encoding="utf-8")

    # 1) 自定义按目录名排除
    priv_dir = root / "PrivateArchive"
    priv_dir.mkdir()
    (priv_dir / "hidden_doc.md").write_text("EXCLUDED_BY_DIR_NAME_MARKER", encoding="utf-8")

    # 2) 自定义按路径片段排除
    frag_dir = root / "projects" / "old_drafts"
    frag_dir.mkdir(parents=True)
    (frag_dir / "legacy.md").write_text("EXCLUDED_BY_PATH_FRAGMENT_MARKER", encoding="utf-8")

    # 3) 系统目录自动跳过
    for sys_d in ("Windows", "AppData", "Library", "Program Files"):
        sd = root / sys_d
        sd.mkdir()
        (sd / "sys_noise.txt").write_text(f"SYSTEM_NOISE_{sys_d}", encoding="utf-8")

    # 4) 敏感词过滤（内置 + 自定义）
    (root / "个人银行流水_2026.txt").write_text("BUILTIN_SENSITIVE_MARKER", encoding="utf-8")
    (root / "内部机密工资条.md").write_text("CUSTOM_KEYWORD_SENSITIVE_MARKER", encoding="utf-8")

    # 5) 构造符号链接循环（指向父目录）
    loop_link = root / "cyclic_parent_link"
    try:
        os.symlink(str(root), str(loop_link), target_is_directory=True)
        has_symlink = True
    except (OSError, NotImplementedError):
        has_symlink = False

    client = TestClient(web_app.app)
    assert client.post("/api/config/sources", json={"path": str(root)}).status_code == 200

    # 保存自定义排除规则并验证 GET/POST 与 config.ini 落盘
    save_resp = client.post(
        "/api/config/excludes",
        json={
            "exclude_dirs": ["PrivateArchive", "projects/old_drafts"],
            "exclude_keywords": "工资条, 身份证",
        },
    )
    assert save_resp.status_code == 200
    get_resp = client.get("/api/config/excludes")
    assert get_resp.status_code == 200
    ex_data = get_resp.json()
    assert "PrivateArchive" in ex_data["exclude_dirs"]
    assert "projects/old_drafts" in ex_data["exclude_dirs"]
    assert "工资条" in ex_data["exclude_keywords"]

    events = []
    ok, msg = indexer.build_index(
        callback=lambda s, p, m, d=None: events.append((s, p, m, d or {})),
        enable_vector=False,
    )
    assert ok is True, msg
    done_data = next(e[3] for e in reversed(events) if e[0] == "done")
    report = done_data["scan_report"]

    # 仅 keep_valid.md 被索引
    assert done_data["files"] == 1
    assert report["counts"]["privacy_filtered"] == 2
    assert report["counts"]["excluded_dirs"] >= 6
    if has_symlink:
        assert report["counts"]["symlink_skipped"] >= 1

    # 验证检索结果中不包含任何被排除内容
    web_app.engine.load()
    hit_keep = web_app.engine.search_local("VALID_KEEP_ANCHOR", use_vector="off")
    assert len(hit_keep["results"]) == 1
    for forbidden in (
        "EXCLUDED_BY_DIR_NAME_MARKER",
        "EXCLUDED_BY_PATH_FRAGMENT_MARKER",
        "SYSTEM_NOISE_Windows",
        "BUILTIN_SENSITIVE_MARKER",
        "CUSTOM_KEYWORD_SENSITIVE_MARKER",
    ):
        assert web_app.engine.search_local(forbidden, use_vector="off")["results"] == []


# ==============================================================================
# 3. POST /api/scan/cancel 安全中断且不损坏原有 SQLite 索引
# ==============================================================================


def test_scan_cancel_safely_preserves_existing_sqlite_index(tmp_path, isolated_env, monkeypatch):
    docs_dir = tmp_path / "cancel_corpus"
    docs_dir.mkdir()
    (docs_dir / "base_01.md").write_text("# 基线文档一\n核心基线锚点 BASELINE_KEEP_ALPHA。\n", encoding="utf-8")
    (docs_dir / "base_02.md").write_text("# 基线文档二\n核心基线锚点 BASELINE_KEEP_BETA。\n", encoding="utf-8")

    client = TestClient(web_app.app)
    assert client.post("/api/config/sources", json={"path": str(docs_dir)}).status_code == 200

    # 先完成一次基线建库
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok is True
    web_app.engine.load()
    assert len(web_app.engine.search_local("BASELINE_KEEP_ALPHA", use_vector="off")["results"]) == 1

    # 新增 25 份文档，并放慢 extract_document 以便稳定在中途触发取消
    for i in range(1, 26):
        (docs_dir / f"extra_{i:02d}.md").write_text(
            f"# 批量新增文档 {i}\n内容锚点 EXTRA_BATCH_{i:02d}。\n",
            encoding="utf-8",
        )

    orig_extract = indexer.extract_document
    entered_second = threading.Event()
    call_counter = {"n": 0}

    def _slow_extract(fp: str):
        call_counter["n"] += 1
        if call_counter["n"] >= 2:
            entered_second.set()
        time.sleep(0.06)
        return orig_extract(fp)

    monkeypatch.setattr(indexer, "extract_document", _slow_extract)

    start_resp = client.post("/api/scan")
    assert start_resp.status_code == 200
    assert start_resp.json()["status"] == "started"

    assert entered_second.wait(timeout=5.0), "扫描线程未在预期时间内进入解析循环"
    cancel_resp = client.post("/api/scan/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["cancelled"] is True

    # 等待后台线程安全退出
    deadline = time.time() + 10.0
    final_prog = {}
    while time.time() < deadline:
        st = client.get("/api/scan/progress").json()
        if not st["is_indexing"]:
            final_prog = st
            break
        time.sleep(0.05)

    assert final_prog, "后台扫描线程未在超时前结束"
    assert final_prog["progress"]["status"] == "cancelled"
    assert final_prog["scan_report"]["cancelled"] is True
    # 确认并未全部跑完 25 份新文件，确实中途取消
    assert call_counter["n"] < 25

    # 验证 SQLite 完整性无损坏
    db_file = app_paths.get_db_file()
    conn = sqlite3.connect(str(db_file))
    try:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
    finally:
        conn.close()
    assert integrity == "ok"

    # 验证原有基线索引依然完整可查
    res_a = client.post("/api/search", json={"query": "BASELINE_KEEP_ALPHA"}).json()
    res_b = client.post("/api/search", json={"query": "BASELINE_KEEP_BETA"}).json()
    assert len(res_a["results"]) >= 1
    assert len(res_b["results"]) >= 1


# ==============================================================================
# 4. scan_report 跳过/失败原因分类与失败文件重试入口
# ==============================================================================


def test_scan_report_categorizes_skips_failures_and_supports_retry(tmp_path, isolated_env):
    docs_dir = tmp_path / "report_corpus"
    docs_dir.mkdir()

    # 正常文件
    (docs_dir / "good_note.md").write_text("# 正常笔记\n主索引验证词 GOOD_NOTE_ANCHOR。\n", encoding="utf-8")
    # 扫描版无文本 PDF
    shutil.copyfile(FIXTURES_DIR / "folder_ops" / "scanned_image_only.pdf", docs_dir / "scan_only.pdf")
    # 敏感词文件
    (docs_dir / "年度对账单_2026.txt").write_text("敏感账单", encoding="utf-8")
    # 过大文件（调低 max_upload_mb = 1 触发 >1MB 跳过）
    (docs_dir / "huge_log.txt").write_bytes(b"A" * (1024 * 1024 + 512))
    # 损坏的 DOCX
    broken_docx = docs_dir / "broken_doc.docx"
    broken_docx.write_bytes(b"NOT_A_VALID_DOCX_ZIP_PAYLOAD")

    cfg = app_paths.get_config_file()
    config_io.upsert_source(cfg, str(docs_dir))
    config_io.update_section(cfg, "SYSTEM", {"max_upload_mb": "1"})

    events = []
    ok, _ = indexer.build_index(
        callback=lambda s, p, m, d=None: events.append((s, p, m, d or {})),
        enable_vector=False,
    )
    assert ok is True
    report = next(e[3]["scan_report"] for e in reversed(events) if e[0] == "done")
    counts = report["counts"]
    assert counts["scanned_pdf"] == 1
    assert counts["too_large"] == 1
    assert counts["privacy_filtered"] == 1
    assert counts["error"] == 1
    assert str(broken_docx.resolve()) in [str(Path(p).resolve()) for p in report["retryable_files"]]

    # 修复损坏 DOCX，通过 retry_files 仅重试失败文件且保留原有正常索引
    d = docx.Document()
    d.add_paragraph("修复后的文档内容 RETRY_RECOVERED_ANCHOR。")
    d.save(str(broken_docx))

    retry_events = []
    ok_retry, _ = indexer.build_index(
        callback=lambda s, p, m, d=None: retry_events.append((s, p, m, d or {})),
        enable_vector=False,
        retry_files=report["retryable_files"],
    )
    assert ok_retry is True
    retry_report = next(e[3]["scan_report"] for e in reversed(retry_events) if e[0] == "done")
    assert retry_report["counts"]["error"] == 0

    web_app.engine.load()
    assert len(web_app.engine.search_local("RETRY_RECOVERED_ANCHOR", use_vector="off")["results"]) >= 1
    assert len(web_app.engine.search_local("GOOD_NOTE_ANCHOR", use_vector="off")["results"]) >= 1


# ==============================================================================
# 5. scripts/benchmark_scale.py --count 50 轻量冒烟单测
# ==============================================================================


def test_benchmark_scale_smoke_50_docs_and_auto_cleanup(tmp_path):
    bench_dir = tmp_path / "bench_smoke_50"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "benchmark_scale.py"),
            "--count",
            "50",
            "--workdir",
            str(bench_dir),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=90,
        check=True,
    )
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["corpus"]["generated_docs"] == 50
    assert data["full_scan"]["indexed_files"] == 50
    assert data["full_scan"]["indexed_chunks"] >= 50
    assert data["incremental_scan"]["verified_searchable"] is True
    assert data["incremental_scan"]["parsed_files"] == 2
    assert data["incremental_scan"]["reused_files"] == 49
    assert data["search_fts5"]["query_count"] == 50
    assert data["search_fts5"]["hit_rate_pct"] >= 90.0
    for fmt in ("md", "html", "csv", "xlsx"):
        assert fmt in data["export"]
        assert data["export"][fmt]["rows"] >= 10
    # 临时目录自动清理校验
    assert not bench_dir.exists()


# ==============================================================================
# 6. 发布前安全与合规审计 0 违规
# ==============================================================================


def test_pre_release_audit_zero_violations_after_p2_5():
    report = pre_release_audit.run_audit(REPO_ROOT)
    assert report["ok"] is True, f"发布审计存在违规：{report['violations']}"
