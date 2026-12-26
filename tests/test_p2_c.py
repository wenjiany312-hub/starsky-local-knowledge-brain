"""星空本地知识大脑 · P2-C（本机轻量模型自动发现、多档位模型池与协作路由、标准本地 MCP Server）自动化测试套件。"""
from __future__ import annotations

import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app_paths
import config_io
import indexer
import model_adapter
import notes_store
import web_app
from tests.build_fixtures import FIXTURES_DIR, build_all

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def ensure_fixtures_ready():
    build_all(force=False)


@pytest.fixture()
def isolated_p2c_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "p2c_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STARSKY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STARSKY_DISABLE_SHUTDOWN", "1")
    app_paths.ensure_config_exists()
    web_app.engine.documents = []
    web_app.engine.vectors = None
    web_app.engine._last_loaded_dir = ""
    return data_dir


def _start_mock_server(handler_cls):
    server = socketserver.TCPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port


# ==============================================================================
# 1. 本机多端口轻量模型自动发现 + 绕过系统代理 + 轻量推荐标签
# ==============================================================================


def test_local_multi_service_discover_proxy_bypass_and_lightweight_tags(isolated_p2c_env, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")

    class _MockOllama(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/tags":
                body = json.dumps({"models": [{"name": "qwen2.5:3b"}, {"name": "llama3.2:3b"}]}).encode("utf-8")
            else:
                body = json.dumps({"data": [{"id": "qwen2.5:3b"}, {"id": "qwen2.5:32b"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    class _MockLMStudio(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"data": [{"id": "gemma-2-2b-it"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    s1, p1 = _start_mock_server(_MockOllama)
    s2, p2 = _start_mock_server(_MockLMStudio)
    try:
        client = TestClient(web_app.app)
        resp = client.post(
            "/api/models/local_discover",
            json={
                "strict_offline": True,
                "endpoints": [
                    {"id": "ollama", "name": "Ollama", "provider": "ollama", "api_base": f"http://127.0.0.1:{p1}"},
                    {"id": "lmstudio", "name": "LM Studio", "provider": "lmstudio", "api_base": f"http://127.0.0.1:{p2}"},
                    {"id": "offline_one", "name": "llama-server", "provider": "llama_server", "api_base": "http://127.0.0.1:9"},
                ],
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["online_services"] == 2
        assert "qwen2.5:3b" in data["models"]
        assert "llama3.2:3b" in data["models"]
        assert "gemma-2-2b-it" in data["models"]

        rec_ids = {m["id"] for m in data["recommended_lightweight"]}
        assert "qwen2.5:3b" in rec_ids
        assert "llama3.2:3b" in rec_ids
        assert "gemma-2-2b-it" in rec_ids
        assert "qwen2.5:32b" not in rec_ids

        # 验证 32B 推荐 standard，3B 推荐 compact
        ollama_svc = [s for s in data["services"] if s["id"] == "ollama"][0]
        by_id = {m["id"]: m for m in ollama_svc["models_detail"]}
        assert by_id["qwen2.5:3b"]["badge"] == "轻量检索推荐"
        assert by_id["qwen2.5:3b"]["suggested_context_profile"] == "compact"
        assert by_id["qwen2.5:32b"]["suggested_context_profile"] == "standard"
    finally:
        s1.shutdown()
        s1.server_close()
        s2.shutdown()
        s2.server_close()


# ==============================================================================
# 2. 上下文自适应裁剪 + 多档位模型池 CRUD/切换/脱敏 + 协作路由与 strict_offline 硬拦截
# ==============================================================================


def test_context_profile_policy_and_compact_truncation():
    local_small = model_adapter.resolve_context_policy({"mode": "local", "model_name": "qwen2.5:3b", "context_profile": "auto"})
    assert local_small["effective_profile"] == "compact"
    assert local_small["top_k"] == 3
    assert local_small["max_context_chars"] == 2400
    assert local_small["compact_prompt"] is True

    cloud_auto = model_adapter.resolve_context_policy({"mode": "cloud_cn", "model_name": "deepseek-chat", "context_profile": "auto"})
    assert cloud_auto["effective_profile"] == "standard"
    assert cloud_auto["top_k"] == 5
    assert cloud_auto["max_context_chars"] == 6000

    deep_explicit = model_adapter.resolve_context_policy({"mode": "local", "model_name": "qwen2.5:3b", "context_profile": "deep"})
    assert deep_explicit["top_k"] == 8
    assert deep_explicit["max_context_chars"] == 12000

    # 验证 compact 上下文严格按 2400 字裁剪
    fake_chunks = [
        {"file_name": f"doc_{i}.txt", "location": f"第 {i} 页", "category": "测试", "content": "数据指标" * 500}
        for i in range(1, 6)
    ]
    ctx = model_adapter.build_context_text(fake_chunks, max_context_chars=2400)
    assert len(ctx) <= 2400
    assert "[1] 文件：doc_1.txt" in ctx


def test_model_profiles_crud_masking_and_activation(isolated_p2c_env):
    client = TestClient(web_app.app)

    r_create = client.post(
        "/api/model_profiles",
        json={
            "name": "开放聚合网关档",
            "mode": "cloud_global",
            "provider": "open_gateway",
            "api_base": "https://openrouter.ai/api/v1",
            "api_key": "sk-openrouter-secret-99887766",
            "model_name": "openai/gpt-4o-mini",
            "context_profile": "standard",
            "activate": False,
        },
    )
    assert r_create.status_code == 200
    prof = r_create.json()["profile"]
    assert "99887766" not in json.dumps(prof)
    assert prof["api_key_masked"] == "sk-o...7766"
    assert prof["has_api_key"] is True

    # 列出全部档位：严格脱敏
    r_list = client.get("/api/model_profiles")
    assert r_list.status_code == 200
    raw_list_json = json.dumps(r_list.json(), ensure_ascii=False)
    assert "99887766" not in raw_list_json
    assert len(r_list.json()["profiles"]) >= 2

    # 激活开放聚合网关档 -> 顶栏数据边界即时切换为 orange
    r_act = client.post(f"/api/model_profiles/{prof['id']}/activate")
    assert r_act.status_code == 200
    assert r_act.json()["boundary"]["color"] == "orange"
    assert client.get("/api/system_info").json()["ai_model"]["model_name"] == "openai/gpt-4o-mini"

    # 删除档位
    r_del = client.delete(f"/api/model_profiles/{prof['id']}")
    assert r_del.status_code == 200


def test_two_stage_pipeline_and_strict_offline_guard(isolated_p2c_env):
    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok is True

    client = TestClient(web_app.app)

    # 1. strict_offline=True 时，二段协作路由的外网强模型必须被代码层硬拦截
    p_local = client.post(
        "/api/model_profiles",
        json={
            "name": "本机小模型",
            "mode": "local",
            "provider": "ollama",
            "api_base": "http://127.0.0.1:11434/v1",
            "api_key": "",
            "model_name": "qwen2.5:3b",
            "strict_offline": True,
            "activate": True,
        },
    ).json()["profile"]
    p_cloud = client.post(
        "/api/model_profiles",
        json={
            "name": "外网强模型",
            "mode": "cloud_cn",
            "provider": "deepseek",
            "api_base": "https://api.deepseek.com/v1",
            "api_key": "sk-synthetic-cloud-12345678",
            "model_name": "deepseek-chat",
            "activate": False,
        },
    ).json()["profile"]

    r_blocked = client.post(
        "/api/ask_stream",
        json={
            "query": "否定词规则是什么",
            "pipeline_mode": "local_then_cloud",
            "local_profile_id": p_local["id"],
            "cloud_profile_id": p_cloud["id"],
        },
    )
    assert r_blocked.status_code == 200
    evs_blocked = [json.loads(ln) for ln in r_blocked.text.splitlines() if ln.strip()]
    err_evs = [e for e in evs_blocked if e["type"] == "error"]
    assert len(err_evs) == 1
    assert "严格离线" in err_evs[0]["message"]

    # 2. 两段均指向本地 Mock OpenAI 端点时，完整跑通 local_extract -> cloud_synthesis 两段流
    class _Stage1Mock(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            _ = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = b'data: {"choices":[{"delta":{"content":"\xe6\x9c\xac\xe5\x9c\xb0\xe6\x8f\x90\xe7\x82\xbc\xef\xbc\x9a\xe7\x82\xb9\xe5\x87\xbb>15\xe6\xac\xa1\xe6\x97\xa0\xe8\xbd\xac\xe5\x8c\x96\xe5\x90\xa6\xe5\xae\x9a[1]"}}]}\n\ndata: [DONE]\n\n'
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    class _Stage2Mock(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            _ = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = b'data: {"choices":[{"delta":{"content":"\xe6\x9c\x80\xe7\xbb\x88\xe6\xb7\xb1\xe5\xba\xa6\xe6\x96\xb9\xe6\xa1\x88\xef\xbc\x9a\xe6\x89\xa7\xe8\xa1\x8c\xe7\xb2\xbe\xe5\x87\x86\xe5\x90\xa6\xe5\xae\x9a\xe8\xaf\x8d\xe8\xa7\x84\xe5\x88\x99[1]\xe3\x80\x82"}}]}\n\ndata: [DONE]\n\n'
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    s1, p1 = _start_mock_server(_Stage1Mock)
    s2, p2 = _start_mock_server(_Stage2Mock)
    try:
        m1 = client.post(
            "/api/model_profiles",
            json={
                "name": "本地阶段1",
                "mode": "local",
                "provider": "ollama",
                "api_base": f"http://127.0.0.1:{p1}/v1",
                "model_name": "qwen2.5:3b",
                "strict_offline": True,
                "activate": True,
            },
        ).json()["profile"]
        m2 = client.post(
            "/api/model_profiles",
            json={
                "name": "本地模拟强模型阶段2",
                "mode": "cloud_cn",
                "provider": "deepseek",
                "api_base": f"http://127.0.0.1:{p2}/v1",
                "api_key": "sk-mock-stage2-key",
                "model_name": "deepseek-chat",
                "activate": False,
            },
        ).json()["profile"]

        r_pipe = client.post(
            "/api/ask_stream",
            json={
                "query": "否定词规则",
                "pipeline_mode": "local_then_cloud",
                "local_profile_id": m1["id"],
                "cloud_profile_id": m2["id"],
            },
        )
        evs = [json.loads(ln) for ln in r_pipe.text.splitlines() if ln.strip()]
        stages = [e["stage"] for e in evs if e["type"] == "stage"]
        assert stages == ["local_extract", "cloud_synthesis"]
        thinking = "".join(e["content"] for e in evs if e["type"] == "thinking")
        answer = "".join(e["content"] for e in evs if e["type"] == "token")
        assert "本地提炼" in thinking
        assert "最终深度方案" in answer
        assert any(e["type"] == "done" for e in evs)
    finally:
        s1.shutdown()
        s1.server_close()
        s2.shutdown()
        s2.server_close()


# ==============================================================================
# 3. 真实子进程 stdio 端到端测试 mcp_server.py + /api/mcp/config 零密钥校验
# ==============================================================================


def test_mcp_server_stdio_subprocess_e2e_and_config_security(isolated_p2c_env):
    config_io.upsert_source(app_paths.get_config_file(), str(FIXTURES_DIR))
    ok, _ = indexer.build_index(enable_vector=False)
    assert ok is True

    # 先写入一个模拟云端密钥，确保 /api/mcp/config 绝不泄露
    secret_key = "sk-ultra-secret-do-not-leak-99999"
    client = TestClient(web_app.app)
    client.post(
        "/api/config/model",
        json={
            "mode": "cloud_cn",
            "provider": "deepseek",
            "api_base": "https://api.deepseek.com/v1",
            "api_key": secret_key,
            "model_name": "deepseek-chat",
            "strict_offline": True,
        },
    )

    mcp_cfg = client.get("/api/mcp/config")
    assert mcp_cfg.status_code == 200
    cfg_json = mcp_cfg.json()
    assert secret_key not in json.dumps(cfg_json)
    assert cfg_json["transport"] == "stdio"
    assert len(cfg_json["tools"]) == 5
    parsed_snippet = json.loads(cfg_json["client_config_json"])
    srv = parsed_snippet["mcpServers"]["starsky-knowledge-brain"]
    assert srv["args"][0].endswith("mcp_server.py")
    assert Path(srv["env"]["STARSKY_DATA_DIR"]).resolve() == isolated_p2c_env.resolve()

    # 真实启动 mcp_server.py 子进程进行 JSON-RPC 2.0 over stdio 端到端交互
    env = os.environ.copy()
    env["STARSKY_DATA_DIR"] = str(isolated_p2c_env)
    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "mcp_server.py")],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    def send_jsonl(obj):
        raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        proc.stdin.write(raw)
        proc.stdin.flush()

    def recv_jsonl():
        line = proc.stdout.readline()
        assert line, f"MCP stdout EOF; stderr={proc.stderr.read().decode('utf-8', errors='ignore')}"
        return json.loads(line.decode("utf-8"))

    try:
        # 1. initialize
        send_jsonl({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        r_init = recv_jsonl()
        assert r_init["id"] == 1
        assert r_init["result"]["serverInfo"]["name"] == "starsky-local-knowledge-brain"

        # 2. notifications/initialized (无响应) + ping
        send_jsonl({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send_jsonl({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        r_ping = recv_jsonl()
        assert r_ping["id"] == 2 and r_ping["result"] == {}

        # 3. tools/list
        send_jsonl({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        r_tools = recv_jsonl()
        tool_names = [t["name"] for t in r_tools["result"]["tools"]]
        assert tool_names == [
            "search_knowledge",
            "list_knowledge_catalog",
            "read_document_chunks",
            "list_sticky_notes",
            "save_sticky_note",
        ]

        # 4. search_knowledge（查合成 .xmind 夹具）
        send_jsonl({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "search_knowledge", "arguments": {"query": "否定词规则"}}})
        r_search = recv_jsonl()
        assert r_search["result"]["isError"] is False
        search_payload = json.loads(r_search["result"]["content"][0]["text"])
        assert search_payload["hit_count"] >= 1
        assert any(h["file_name"] == "product_mindmap.xmind" and h["location"] == "画布: 新品推广导图" for h in search_payload["results"])

        # 5. list_knowledge_catalog(ext="xmind")
        send_jsonl({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "list_knowledge_catalog", "arguments": {"ext": "xmind"}}})
        r_cat = recv_jsonl()
        cat_payload = json.loads(r_cat["result"]["content"][0]["text"])
        assert cat_payload["total_files"] == 2

        # 6. read_document_chunks 防越权路径 + 正常读取
        send_jsonl({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "read_document_chunks", "arguments": {"file_name": "../../etc/passwd"}}})
        r_forbid = recv_jsonl()
        forbid_payload = json.loads(r_forbid["result"]["content"][0]["text"])
        assert forbid_payload["returned_chunks"] == 0

        send_jsonl({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "read_document_chunks", "arguments": {"file_name": "quarterly_report_cn.pdf"}}})
        r_chunks = recv_jsonl()
        chunks_payload = json.loads(r_chunks["result"]["content"][0]["text"])
        assert chunks_payload["returned_chunks"] == 2
        assert "38.5%" in chunks_payload["chunks"][0]["content"]

        # 7. save_sticky_note + list_sticky_notes
        send_jsonl(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "save_sticky_note",
                    "arguments": {
                        "title": "MCP 外部沉淀便签",
                        "content": "通过标准 stdio MCP 写入的中文核心结论",
                        "category": "MCP测试",
                        "tags": ["MCP", "自动归档"],
                    },
                },
            }
        )
        r_save = recv_jsonl()
        assert r_save["result"]["isError"] is False
        save_payload = json.loads(r_save["result"]["content"][0]["text"])
        assert save_payload["status"] == "ok"

        send_jsonl({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "list_sticky_notes", "arguments": {"category": "MCP测试"}}})
        r_notes = recv_jsonl()
        notes_payload = json.loads(r_notes["result"]["content"][0]["text"])
        assert notes_payload["total"] == 1
        assert notes_payload["notes"][0]["title"] == "MCP 外部沉淀便签"
        assert "中文核心结论" in notes_payload["notes"][0]["content"]

        # 8. 同时验证 Content-Length 帧协议兼容
        framed_req = json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"}).encode("utf-8")
        proc.stdin.write(f"Content-Length: {len(framed_req)}\r\n\r\n".encode("ascii") + framed_req)
        proc.stdin.flush()
        hdr = proc.stdout.readline().decode("ascii").strip()
        assert hdr.lower().startswith("content-length:")
        clen = int(hdr.split(":", 1)[1].strip())
        _blank = proc.stdout.readline()
        framed_body = json.loads(proc.stdout.read(clen).decode("utf-8"))
        assert framed_body["id"] == 10 and framed_body["result"] == {}
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
