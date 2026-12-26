"""星空本地知识大脑 · P0 合规、解析、检索、模型适配、安全边界与导出全量自动化测试套件。"""
from __future__ import annotations

import http.server
import io
import json
import os
import re
import socketserver
import subprocess
import threading
from pathlib import Path

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

import app_paths
import config_io
import exporter
import indexer
import model_adapter
import security_utils
import web_app
from tests.build_fixtures import FIXTURES_DIR, build_all

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def ensure_fixtures():
    build_all(force=False)
    assert (FIXTURES_DIR / "folder_ops" / "quarterly_report_cn.pdf").exists()


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    """为每个测试用例隔离独立 STARSKY_DATA_DIR，不污染工作区或本机目录。"""
    data_dir = tmp_path / "user_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STARSKY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STARSKY_DISABLE_SHUTDOWN", "1")
    app_paths.ensure_config_exists()
    web_app.engine.documents = []
    web_app.engine.vectors = None
    web_app.engine._last_loaded_dir = ""
    return data_dir


# ==============================================================================
# 1. 依赖合规与零 PyMuPDF / fitz 检查
# ==============================================================================


def test_zero_pymupdf_and_compliant_dependencies():
    req_text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    pyproj_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    licenses_text = (REPO_ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")

    for content in (req_text, pyproj_text):
        assert "pymupdf" not in content.lower()
        assert "fitz" not in content.lower()
        assert "requests" not in content.lower()
        assert "pypdfium2" in content.lower()
        assert "pypdf" in content.lower()
        assert "httpx" in content.lower()
        assert "numpy<2" not in content.lower().replace(" ", "")
        assert "onnxruntime<1.20" not in content.lower().replace(" ", "")

    # 检查项目源码无 PyMuPDF / fitz 导入
    for py_file in REPO_ROOT.glob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert re.search(r"^\s*(import|from)\s+(fitz|pymupdf)\b", src, re.MULTILINE) is None, f"{py_file.name} still imports PyMuPDF/fitz"

    # 许可证清单包含 marked.min.js、pypdfium2、httpx，且不引入 AGPL/GPL 依赖
    assert "marked.min.js" in licenses_text
    assert "pypdfium2" in licenses_text
    assert "httpx" in licenses_text
    assert "config.example.ini" in str(REPO_ROOT / "config.example.ini")
    assert (REPO_ROOT / "config.example.ini").exists()


# ==============================================================================
# 2. 合成脱敏夹具解析（中文 PDF 页码 / 扫描 PDF 提示 / DOCX 表格 / 多 Sheet XLSX / MD / TXT）
# ==============================================================================


def test_extract_chinese_pdf_preserves_pages():
    pdf_path = FIXTURES_DIR / "folder_ops" / "quarterly_report_cn.pdf"
    doc = indexer.extract_document(str(pdf_path))
    assert not doc.is_scanned_pdf
    assert doc.page_count == 2
    assert len(doc.segments) == 2
    assert doc.segments[0].location == "第 1 页"
    assert "38.5%" in doc.segments[0].text
    assert "库存周转天数" in doc.segments[0].text
    assert doc.segments[1].location == "第 2 页"
    assert "严格离线开关" in doc.segments[1].text


def test_extract_scanned_pdf_warns_clearly():
    scanned_path = FIXTURES_DIR / "folder_ops" / "scanned_image_only.pdf"
    doc = indexer.extract_document(str(scanned_path))
    assert doc.is_scanned_pdf is True
    assert doc.segments == []
    assert "扫描版" in doc.warning or "OCR" in doc.warning


def test_extract_docx_includes_paragraphs_and_tables():
    docx_path = FIXTURES_DIR / "folder_ops" / "budget_plan.docx"
    doc = indexer.extract_document(str(docx_path))
    locs = [s.location for s in doc.segments]
    joined = "\n".join(s.text for s in doc.segments)
    assert "正文" in locs
    assert "表格 1" in locs
    assert "28%" in joined
    assert "SKU-ALPHA-01" in joined
    assert "18.5%" in joined
    assert "60天" in joined


def test_extract_multisheet_xlsx_beyond_three_sheets():
    xlsx_path = FIXTURES_DIR / "folder_ops" / "cost_and_keywords.xlsx"
    doc = indexer.extract_document(str(xlsx_path))
    locs = [s.location for s in doc.segments]
    assert len(doc.segments) == 4
    assert "Sheet: 费用测算" in locs
    assert "Sheet: 关键词清单" in locs
    assert "Sheet: 供应商交期" in locs
    assert "Sheet: 第四页补充" in locs
    sheet4 = [s for s in doc.segments if s.location == "Sheet: 第四页补充"][0]
    assert "跌落测试" in sheet4.text
    assert "1.2米六面无破损" in sheet4.text


def test_chunk_text_removes_50_chunk_hard_limit():
    long_text = ("测试段落数据用于验证超过五十切片不再硬截断。" * 4000)
    chunks = indexer.chunk_text(long_text, chunk_size=300, overlap=50, max_chunks=200)
    assert len(chunks) > 50
    assert len(chunks) <= 200


# ==============================================================================
# 3. 增量建库与纯本地极速直搜（含范围过滤与真实毫秒耗时）
# ==============================================================================


def test_incremental_build_and_pure_local_search(isolated_env):
    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))

    events_first = []
    ok1, msg1 = indexer.build_index(
        callback=lambda st, pct, msg, data=None: events_first.append((st, pct, msg, data)),
        enable_vector=False,
    )
    assert ok1 is True, msg1
    done1 = [e[3] for e in events_first if e[0] == "done"][-1]
    assert done1["parsed_files"] >= 6
    assert done1["reused_files"] == 0
    assert done1["chunks"] >= 9
    assert len(done1["warnings"]) == 1  # scanned_image_only.pdf

    # 第二次无文件变更，应 100% 增量复用，不重新解析
    events_second = []
    ok2, msg2 = indexer.build_index(
        callback=lambda st, pct, msg, data=None: events_second.append((st, pct, msg, data)),
        enable_vector=False,
    )
    assert ok2 is True, msg2
    done2 = [e[3] for e in events_second if e[0] == "done"][-1]
    assert done2["parsed_files"] == 0
    assert done2["reused_files"] == done1["parsed_files"]

    # 纯本地关键词直搜（完全不调用任何外部 LLM）
    client = TestClient(web_app.app)

    r1 = client.post("/api/search", json={"query": "复购率"}).json()
    assert r1["mode"] == "local_keyword"
    assert isinstance(r1["search_ms"], (int, float)) and r1["search_ms"] >= 0
    assert len(r1["results"]) >= 1
    assert r1["results"][0]["file_name"] == "quarterly_report_cn.pdf"
    assert r1["results"][0]["location"] == "第 1 页"

    r_table = client.post("/api/search", json={"query": "SKU-ALPHA-01"}).json()
    assert any(x["file_name"] == "budget_plan.docx" and x["location"] == "表格 1" for x in r_table["results"])

    r_sheet4 = client.post("/api/search", json={"query": "1.2米六面无破损"}).json()
    assert any(x["file_name"] == "cost_and_keywords.xlsx" and x["location"] == "Sheet: 第四页补充" for x in r_sheet4["results"])

    # 目录范围限定测试：只搜 folder_tech，应过滤掉 folder_ops 里的文件
    tech_dir = str(FIXTURES_DIR / "folder_tech")
    r_scoped = client.post("/api/search", json={"query": "跌落测试", "scope_paths": [tech_dir]}).json()
    assert len(r_scoped["results"]) >= 1
    assert all("folder_tech" in item["source"] for item in r_scoped["results"])
    assert not any(item["file_name"] == "cost_and_keywords.xlsx" for item in r_scoped["results"])


# ==============================================================================
# 4. 模型适配层（全部 6 个代码阻断点实测）
# ==============================================================================


def test_model_key_validation_local_vs_cloud():
    # Blocker 1: local 模式允许空 Key
    url, headers = model_adapter.validate_for_request(
        {"mode": "local", "api_base": "http://127.0.0.1:11434/v1", "api_key": "", "strict_offline": True}
    )
    assert url == "http://127.0.0.1:11434/v1/chat/completions"
    assert "Authorization" in headers

    # 云端模式拦截空 Key 与占位 Key
    for bad_key in ("", "sk-", "在此处填入你的密钥", "your-api-key"):
        with pytest.raises(model_adapter.ModelConfigError):
            model_adapter.validate_for_request(
                {"mode": "cloud_cn", "api_base": "https://api.deepseek.com/v1", "api_key": bad_key, "strict_offline": False}
            )


def test_url_normalization_matrix():
    # Blocker 2: 裸域名 / /v1 / /compatible-mode/v1 / /api/paas/v4 / /v1beta/openai / 已带完整路径
    cases = [
        ("https://api.deepseek.com", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com/", "https://api.deepseek.com/v1/chat/completions"),
        ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1/chat/completions"),
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"),
        ("https://open.bigmodel.cn/api/paas/v4", "https://open.bigmodel.cn/api/paas/v4/chat/completions"),
        ("https://generativelanguage.googleapis.com/v1beta/openai", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
        ("https://api.deepseek.com/chat/completions", "https://api.deepseek.com/chat/completions"),
    ]
    for raw, expected in cases:
        assert model_adapter.normalize_chat_url(raw) == expected

    assert model_adapter.normalize_models_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434/v1/models"
    assert model_adapter.normalize_models_url("http://127.0.0.1:11434/v1/chat/completions") == "http://127.0.0.1:11434/v1/models"


def test_loopback_bypasses_http_proxy_and_discovers_models(monkeypatch):
    # Blocker 3: 即使环境变量设置了坏代理 HTTP_PROXY，对 127.0.0.1 的请求也必须绕过代理成功访问
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"data": [{"id": "qwen2.5:7b"}, {"id": "deepseek-r1:7b"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        client = model_adapter.build_httpx_client(f"http://127.0.0.1:{port}/v1")
        assert client._trust_env is False
        client.close()

        res = model_adapter.discover_local_models(f"http://127.0.0.1:{port}/v1", strict_offline=True)
        assert res["ok"] is True
        assert "qwen2.5:7b" in res["models"]
        assert "deepseek-r1:7b" in res["models"]
    finally:
        server.shutdown()
        server.server_close()


def test_strict_offline_blocks_external_urls():
    # Blocker 4: 严格离线模式代码层硬拦截任何非 loopback 请求
    with pytest.raises(model_adapter.StrictOfflineBlockedError):
        model_adapter.assert_network_allowed("https://api.deepseek.com/v1/chat/completions", strict_offline=True)

    events = list(
        model_adapter.stream_chat(
            {
                "mode": "cloud_cn",
                "api_base": "https://api.deepseek.com/v1",
                "api_key": "sk-real-looking-test-key",
                "model_name": "deepseek-chat",
                "strict_offline": True,
            },
            [{"role": "user", "content": "hi"}],
        )
    )
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "严格离线" in events[0]["message"]


def test_sse_parser_handles_data_spacing_reasoning_think_and_errors():
    # Blocker 5: 兼容 data: 与 data: 、reasoning_content、跨 chunk <think>...</think> 以及 error 事件
    lines = [
        'data:{"choices":[{"delta":{"reasoning_content":"先分析页码"}}]}',
        'data: {"choices":[{"delta":{"content":"<thi"}}]}',
        'data:{"choices":[{"delta":{"content":"nk>内部思考</th"}}]}',
        'data: {"choices":[{"delta":{"content":"ink>最终结论[1]"}}]}',
        "data: [DONE]",
    ]
    events = list(model_adapter.parse_sse_lines(lines))
    thinking = "".join(e["content"] for e in events if e["type"] == "thinking")
    tokens = "".join(e["content"] for e in events if e["type"] == "token")
    assert thinking == "先分析页码内部思考"
    assert tokens == "最终结论[1]"

    err_events = list(model_adapter.parse_sse_lines(['data: {"error":{"message":"Quota exceeded"}}']))
    assert err_events == [{"type": "error", "message": "Quota exceeded"}]


def test_model_config_endpoints_persist_and_mask(isolated_env):
    # Blocker 6: /api/config/model GET 脱敏 + POST 持久化到 STARSKY_DATA_DIR/config.ini
    client = TestClient(web_app.app)
    resp_save = client.post(
        "/api/config/model",
        json={
            "mode": "cloud_cn",
            "provider": "deepseek",
            "api_base": "https://api.deepseek.com/v1",
            "api_key": "sk-synthetic-demo-99887766",
            "model_name": "deepseek-chat",
            "strict_offline": True,
            "prompt_preset": "ecommerce_amazon",
        },
    )
    assert resp_save.status_code == 200
    saved = resp_save.json()["config"]
    assert saved["api_key_masked"] == "sk-s...7766"
    assert "99887766" not in json.dumps(saved)
    assert saved["strict_offline"] is True
    assert saved["boundary"]["color"] == "green"

    resp_get = client.get("/api/config/model")
    assert resp_get.status_code == 200
    assert resp_get.json()["model_name"] == "deepseek-chat"
    assert resp_get.json()["prompt_preset"] == "ecommerce_amazon"

    # 测试连接在 strict_offline=True 下应拦截外网 DeepSeek
    resp_test = client.post("/api/models/test", json={})
    assert resp_test.json()["ok"] is False
    assert "严格离线" in resp_test.json()["message"]


# ==============================================================================
# 5. 安全边界（XSS 消毒 / 上传校验 / 越权路径拦截）
# ==============================================================================


def test_xss_sanitizer_and_frontend_hygiene():
    html_src = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    # 禁止原生 alert() / confirm() 与外网 CDN
    assert re.search(r"\bwindow\.alert\s*\(|\balert\s*\(", html_src) is None
    assert re.search(r"\bwindow\.confirm\s*\(|\bconfirm\s*\(", html_src) is None
    assert "cdn.jsdelivr.net" not in html_src
    assert "unpkg.com" not in html_src
    # 删除假耗时与假统计
    assert "~5.4 ms" not in html_src
    assert "20745" not in html_src
    assert "13176" not in html_src
    assert "4058" not in html_src

    # 使用 Node 直接单测 sanitizer.js 消毒规则
    js_test = """
const s = require('./sanitizer.js');
const dirty = '<p>正常</p><script>alert(1)</script><img src=x onerror="alert(2)"><a href="javascript:alert(3)">bad</a><svg onload=alert(4)></svg>';
const out = s.sanitizeHtml(dirty);
if (out.includes('<script') || out.includes('onerror') || out.includes('javascript:') || out.includes('<svg') || out.includes('onload')) {
  console.error('XSS LEAK:', out);
  process.exit(1);
}
if (!out.includes('正常')) {
  console.error('MISSING SAFE CONTENT:', out);
  process.exit(1);
}
if (s.sanitizeUrl('java\\tscript:alert(1)') !== '') {
  console.error('URL BYPASS');
  process.exit(1);
}
if (s.sanitizeUrl('https://example.com/doc') !== 'https://example.com/doc') {
  console.error('VALID URL DROPPED');
  process.exit(1);
}
console.log('SANITIZER_OK');
"""
    res = subprocess.run(["node", "-e", js_test], cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "SANITIZER_OK" in res.stdout


def test_upload_hardening_and_collision_rename(isolated_env):
    client = TestClient(web_app.app)

    # 非白名单后缀拒绝
    r_bad = client.post("/api/upload", files=[("files", ("payload.exe", b"MZ123", "application/octet-stream"))])
    assert r_bad.status_code == 400
    assert r_bad.json()["count"] == 0
    assert len(r_bad.json()["rejected"]) == 1

    # 路径穿越文件名清洗 + 重名自动重命名
    r1 = client.post("/api/upload", files=[("files", ("../../secret_note.txt", "第一版测试内容".encode("utf-8"), "text/plain"))])
    assert r1.status_code == 200
    assert r1.json()["files"] == ["secret_note.txt"]

    r2 = client.post("/api/upload", files=[("files", ("secret_note.txt", "第二版测试内容".encode("utf-8"), "text/plain"))])
    assert r2.status_code == 200
    assert r2.json()["files"] == ["secret_note_2.txt"]

    upload_dir = app_paths.get_upload_dir()
    assert (upload_dir / "secret_note.txt").exists()
    assert (upload_dir / "secret_note_2.txt").exists()


def test_open_location_blocks_unauthorized_paths(isolated_env, monkeypatch):
    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))
    client = TestClient(web_app.app)

    # 越权系统路径必须 403 拒绝
    for forbidden in ("/etc/hosts", "/etc/passwd", str(FIXTURES_DIR / ".." / ".." / "web_app.py")):
        r = client.post("/api/open_location", json={"path": forbidden})
        assert r.status_code == 403, f"Expected 403 for {forbidden}, got {r.status_code}"
        r2 = client.post("/api/open_file", json={"path": forbidden})
        assert r2.status_code == 403

    # 白名单内真实文件允许调用（mock 掉系统 open 避免测试期间弹出 Finder）
    called = []
    monkeypatch.setattr(security_utils, "open_file_location", lambda p: (called.append(str(p)) or True, "mocked ok"))
    valid_file = str(FIXTURES_DIR / "folder_ops" / "quarterly_report_cn.pdf")
    r_ok = client.post("/api/open_location", json={"path": valid_file})
    assert r_ok.status_code == 200
    assert len(called) == 1


# ==============================================================================
# 6. 多格式导出（MD / HTML / CSV / XLSX）与便签贴 CRUD
# ==============================================================================


def test_export_endpoints_produce_valid_artifacts(isolated_env):
    client = TestClient(web_app.app)
    payload = {
        "kind": "search",
        "title": "季度指标核查报告",
        "query": "复购率与跌落测试",
        "answer": "核心结论：复购率 38.5%[1]，跌落测试 1.2 米六面无破损[2]。",
        "items": [
            {
                "file_name": "quarterly_report_cn.pdf",
                "category": "folder_ops",
                "location": "第 1 页",
                "snippet": "季度复购率达到 38.5%，退货率控制在 2.1% 以内。",
                "score": 0.94,
                "source": str(FIXTURES_DIR / "folder_ops" / "quarterly_report_cn.pdf"),
            },
            {
                "file_name": "cost_and_keywords.xlsx",
                "category": "folder_ops",
                "location": "Sheet: 第四页补充",
                "snippet": "跌落测试 | 1.2米六面无破损 <script>alert(1)</script>",
                "score": 0.89,
                "source": str(FIXTURES_DIR / "folder_ops" / "cost_and_keywords.xlsx"),
            },
        ],
    }

    # Markdown
    r_md = client.post("/api/export/markdown", json=payload)
    assert r_md.status_code == 200
    md_text = r_md.content.decode("utf-8")
    assert "# 季度指标核查报告" in md_text
    assert "quarterly_report_cn.pdf" in md_text
    assert "第 1 页" in md_text

    # HTML（校验 XSS 转义与 @media print）
    r_html = client.post("/api/export/html", json=payload)
    assert r_html.status_code == 200
    html_text = r_html.content.decode("utf-8")
    assert "@media print" in html_text
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text

    # CSV（校验 UTF-8 BOM 与中文内容）
    r_csv = client.post("/api/export/table", json={**payload, "format": "csv"})
    assert r_csv.status_code == 200
    assert r_csv.content.startswith(b"\xef\xbb\xbf")
    csv_text = r_csv.content.decode("utf-8-sig")
    assert "文件名 / 标题" in csv_text
    assert "quarterly_report_cn.pdf" in csv_text
    assert "Sheet: 第四页补充" in csv_text

    # XLSX（用 openpyxl 真实回读校验单元格）
    r_xlsx = client.post("/api/export/table", json={**payload, "format": "xlsx"})
    assert r_xlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content))
    ws = wb.active
    assert ws.cell(1, 2).value == "文件名 / 标题"
    assert ws.cell(2, 2).value == "quarterly_report_cn.pdf"
    assert ws.cell(2, 4).value == "第 1 页"
    assert ws.cell(3, 4).value == "Sheet: 第四页补充"
    wb.close()


def test_sticky_notes_crud_persisted_in_data_dir(isolated_env):
    client = TestClient(web_app.app)
    r_create = client.post(
        "/api/notes",
        json={"title": "库存警戒线", "content": "SKU-ALPHA-01 保持 60 天安全库存", "color": "amber", "tags": ["库存", "复盘"]},
    )
    assert r_create.status_code == 200
    note_id = r_create.json()["note"]["id"]

    r_list = client.get("/api/notes").json()
    assert len(r_list["notes"]) == 1
    assert r_list["notes"][0]["title"] == "库存警戒线"

    r_pin = client.put(f"/api/notes/{note_id}", json={"pinned": True, "color": "sage"})
    assert r_pin.status_code == 200
    assert r_pin.json()["note"]["pinned"] is True
    assert r_pin.json()["note"]["color"] == "sage"

    r_del = client.delete(f"/api/notes/{note_id}")
    assert r_del.status_code == 200
    assert client.get("/api/notes").json()["notes"] == []


def test_ask_stream_end_to_end_with_local_mock_llm(isolated_env):
    """端到端校验 /api/ask_stream：meta 引用 + thinking 拆分 + token + done。"""
    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok is True

    sse_payload = (
        'data: {"choices":[{"delta":{"reasoning_content":"核对第一页数据"}}]}\n\n'
        'data:{"choices":[{"delta":{"content":"<think>再次确认</think>季度复购率为 **38.5%** [1]。"}}]}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")

    class _MockLLM(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(sse_payload)))
            self.end_headers()
            self.wfile.write(sse_payload)

        def log_message(self, fmt, *args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _MockLLM)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        client = TestClient(web_app.app)
        client.post(
            "/api/config/model",
            json={
                "mode": "local",
                "provider": "ollama",
                "api_base": f"http://127.0.0.1:{port}/v1",
                "api_key": "",
                "model_name": "qwen2.5:7b",
                "strict_offline": True,
            },
        )
        resp = client.post("/api/ask_stream", json={"query": "季度复购率是多少"})
        assert resp.status_code == 200
        events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
        types = [e["type"] for e in events]
        assert "meta" in types
        assert "thinking" in types
        assert "token" in types
        assert "done" in types
        meta = [e for e in events if e["type"] == "meta"][0]
        assert len(meta["citations"]) >= 1
        assert meta["citations"][0]["location"] == "第 1 页"
        thinking = "".join(e["content"] for e in events if e["type"] == "thinking")
        answer = "".join(e["content"] for e in events if e["type"] == "token")
        assert "核对第一页数据" in thinking and "再次确认" in thinking
        assert "38.5%" in answer
    finally:
        server.shutdown()
        server.server_close()


def test_rrf_hybrid_fusion_when_vector_loaded(isolated_env):
    """验证当本地向量模型与向量矩阵就绪时，search_local 切换为 hybrid_rrf 融合检索。"""
    import numpy as np

    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok is True
    web_app.engine.load()
    n = len(web_app.engine.documents)
    assert n > 0

    class _DummyEmbed:
        def embed(self, texts):
            for _ in texts:
                yield np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    web_app.engine.vectors = np.tile(np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32), (n, 1))
    web_app.engine.embed_model = _DummyEmbed()
    try:
        out = web_app.engine.search_local("复购率", top_k=5, use_vector="auto")
        assert out["mode"] == "hybrid_rrf"
        assert len(out["results"]) >= 1
        assert out["results"][0]["match_mode"] == "hybrid_rrf"
    finally:
        web_app.engine.embed_model = None
        web_app.engine.vectors = None


def test_ensure_config_never_overwrites_existing(isolated_env):
    cfg_path = app_paths.get_config_file()
    cfg_path.write_text("[SYSTEM]\nport = 8765\n# custom marker keep\n", encoding="utf-8")
    app_paths.ensure_config_exists()
    content = cfg_path.read_text(encoding="utf-8")
    assert "port = 8765" in content
    assert "custom marker keep" in content
