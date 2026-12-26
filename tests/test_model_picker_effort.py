"""星空本地知识大脑 · 模型一键拉取列表、推理强度高中低档 (reasoning_effort) 与多档位迁移/派生测试套件。"""
from __future__ import annotations

import http.server
import json
import socketserver
import sqlite3
import threading
import time
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

import app_paths
import config_io
import model_adapter
import notes_store
import web_app


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "picker_effort_data"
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
# 1. POST /api/models/fetch_list: OpenAI/Ollama 拉取、Bearer、代理绕过、离线拦截、零密钥泄露
# ==============================================================================


def test_fetch_list_openai_bearer_proxy_bypass_and_no_key_leak(isolated_env, monkeypatch):
    """验证 Mock OpenAI 网关拉取列表、附带 Bearer Key、HTTP_PROXY 下 localhost 强制绕过代理、且绝不回传明文 Key。"""
    # 故意设置无效系统代理；即使 mode=cloud_global，只要目标是 loopback 也必须绕过代理
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")

    secret_key = "sk-synthetic-cockpit-gateway-99887766"
    seen_auth: List[str] = []

    class _MockCockpitGateway(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen_auth.append(self.headers.get("Authorization", ""))
            if self.path == "/v1/models":
                body = json.dumps(
                    {
                        "object": "list",
                        "data": [
                            {"id": "gpt-6.3"},
                            {"id": "gpt-6.0"},
                            {"id": "gpt-6.2"},
                            {"id": "gpt-6.2"},  # 重复项用于测试去重
                        ],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                # 模拟错误消息故意回显密钥，校验后端会脱敏不泄露
                err = json.dumps({"error": {"message": f"bad route for key {secret_key}"}}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)

        def log_message(self, fmt, *args):
            pass

    srv, port = _start_mock_server(_MockCockpitGateway)
    try:
        client = TestClient(web_app.app)

        # 1) 直接携带表单 api_key，mode=cloud_global，地址使用 localhost
        resp = client.post(
            "/api/models/fetch_list",
            json={
                "api_base": f"http://localhost:{port}/v1",
                "api_key": secret_key,
                "mode": "cloud_global",
                "strict_offline": False,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["models"] == ["gpt-6.0", "gpt-6.2", "gpt-6.3"]
        assert data["count"] == 3
        assert isinstance(data["latency_ms"], (int, float))
        assert seen_auth[-1] == f"Bearer {secret_key}"
        assert secret_key not in json.dumps(data, ensure_ascii=False)

        # 2) 先保存档位，再以 api_key="" + profile_id 安全复用后端已保存密钥
        prof = client.post(
            "/api/model_profiles",
            json={
                "name": "Cockpit · gpt-6.2 [中档]",
                "mode": "cloud_global",
                "provider": "open_gateway",
                "api_base": f"http://localhost:{port}/v1",
                "api_key": secret_key,
                "model_name": "gpt-6.2",
                "reasoning_effort": "medium",
                "activate": True,
            },
        ).json()["profile"]

        resp_reuse = client.post(
            "/api/models/fetch_list",
            json={
                "profile_id": prof["id"],
                "api_base": f"http://localhost:{port}/v1",
                "api_key": "",
                "mode": "cloud_global",
                "strict_offline": False,
            },
        )
        assert resp_reuse.status_code == 200
        assert resp_reuse.json()["ok"] is True
        assert seen_auth[-1] == f"Bearer {secret_key}"
        assert secret_key not in json.dumps(resp_reuse.json(), ensure_ascii=False)

        # 3) 即使上游错误响应回显了明文 Key，返回中也不得泄露明文 Key
        resp_err = client.post(
            "/api/models/fetch_list",
            json={
                "api_base": f"http://localhost:{port}/badprefix",
                "api_key": secret_key,
                "mode": "cloud_global",
                "strict_offline": False,
            },
        )
        assert resp_err.status_code == 200
        err_data = resp_err.json()
        assert err_data["ok"] is False
        assert secret_key not in json.dumps(err_data, ensure_ascii=False)
    finally:
        srv.shutdown()
        srv.server_close()


def test_fetch_list_strict_offline_blocks_external_and_supports_ollama(isolated_env):
    """验证 strict_offline 硬拦截外网地址，同时支持 Ollama {"models":[{"name":"..."}]} 格式。"""
    client = TestClient(web_app.app)

    r_blocked = client.post(
        "/api/models/fetch_list",
        json={
            "api_base": "https://api.openai.com/v1",
            "api_key": "sk-synthetic-demo-key-1234567890",
            "mode": "cloud_global",
            "strict_offline": True,
        },
    )
    assert r_blocked.status_code == 403
    blk = r_blocked.json()
    assert blk["ok"] is False
    assert "严格离线" in blk["message"]
    assert "1234567890" not in json.dumps(blk, ensure_ascii=False)

    class _MockOllamaTagsOnly(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/tags":
                body = json.dumps({"models": [{"name": "qwen3:8b"}, {"name": "deepseek-r1:7b"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, fmt, *args):
            pass

    srv, port = _start_mock_server(_MockOllamaTagsOnly)
    try:
        r_ol = client.post(
            "/api/models/fetch_list",
            json={
                "api_base": f"http://127.0.0.1:{port}/v1",
                "mode": "local",
                "strict_offline": True,
            },
        )
        assert r_ol.status_code == 200
        ol = r_ol.json()
        assert ol["ok"] is True
        assert ol["models"] == ["deepseek-r1:7b", "qwen3:8b"]
        assert ol["count"] == 2
    finally:
        srv.shutdown()
        srv.server_close()


# ==============================================================================
# 2. reasoning_effort 全链路发送策略 + HTTP 400 自动降级重试
# ==============================================================================


def test_stream_chat_reasoning_effort_auto_levels_and_400_fallback(isolated_env):
    """验证 auto 不发 reasoning_effort、low/medium/high 正确发送，以及 HTTP 400 自动降级重试成功。"""
    captured_payloads: List[Dict[str, Any]] = []
    reject_reasoning = {"enabled": False}

    class _MockChatServer(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            clen = int(self.headers.get("Content-Length", "0"))
            req_obj = json.loads(self.rfile.read(clen).decode("utf-8"))
            captured_payloads.append(req_obj)

            if reject_reasoning["enabled"] and "reasoning_effort" in req_obj:
                err = json.dumps(
                    {"error": {"message": "Unrecognized request argument supplied: reasoning_effort"}}
                ).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return

            body = b'data: {"choices":[{"delta":{"content":"OK-STREAM"}}]}\n\ndata: [DONE]\n\n'
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    srv, port = _start_mock_server(_MockChatServer)
    try:
        base_settings = {
            "mode": "cloud_global",
            "provider": "open_gateway",
            "api_base": f"http://127.0.0.1:{port}/v1",
            "api_key": "sk-synthetic-effort-key-12345678",
            "model_name": "gpt-6.3",
            "strict_offline": False,
            "timeout_sec": 30.0,
        }
        msgs = [{"role": "user", "content": "hi"}]

        # 1) auto -> 不发送 reasoning_effort
        evs_auto = list(model_adapter.stream_chat({**base_settings, "reasoning_effort": "auto"}, msgs))
        assert any(e["type"] == "done" for e in evs_auto)
        assert "reasoning_effort" not in captured_payloads[-1]

        # 2) low / medium / high -> 准确附带 reasoning_effort
        for level in ("low", "medium", "high"):
            evs = list(model_adapter.stream_chat({**base_settings, "reasoning_effort": level}, msgs))
            assert any(e["type"] == "done" for e in evs)
            assert captured_payloads[-1]["reasoning_effort"] == level

        # 3) 上游报 400 不支持 reasoning_effort -> 自动去掉参数重试一次并成功
        captured_payloads.clear()
        reject_reasoning["enabled"] = True
        evs_fb = list(model_adapter.stream_chat({**base_settings, "reasoning_effort": "high"}, msgs))
        tokens = "".join(e.get("content", "") for e in evs_fb if e.get("type") == "token")
        assert tokens == "OK-STREAM"
        assert any(e["type"] == "done" for e in evs_fb)
        assert not any(e["type"] == "error" for e in evs_fb)
        assert len(captured_payloads) == 2
        assert captured_payloads[0].get("reasoning_effort") == "high"
        assert "reasoning_effort" not in captured_payloads[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_config_ini_reasoning_effort_roundtrip(isolated_env):
    """验证 config.ini [AI_MODEL] 读写 reasoning_effort 与非法值安全回退 auto。"""
    cfg_file = app_paths.get_config_file()
    saved = model_adapter.save_model_settings(
        {
            "mode": "cloud_global",
            "provider": "open_gateway",
            "api_base": "http://localhost:53872/v1",
            "api_key": "sk-synthetic-ini-test-99999999",
            "model_name": "gpt-6.3",
            "reasoning_effort": "high",
        },
        cfg_path=cfg_file,
    )
    assert saved["reasoning_effort"] == "high"
    reloaded = model_adapter.load_model_settings(config_io.load_config(cfg_file))
    assert reloaded["reasoning_effort"] == "high"

    saved_bad = model_adapter.save_model_settings({"reasoning_effort": "ultra_invalid"}, cfg_path=cfg_file)
    assert saved_bad["reasoning_effort"] == "auto"


# ==============================================================================
# 3. SQLite 老库自动迁移补列不丢数据 + 同一网关多档位派生与切换
# ==============================================================================


def test_legacy_sqlite_migration_and_multi_effort_profiles_switch(isolated_env):
    """验证老版本 model_profiles 表无 reasoning_effort 列时幂等迁移不丢数据，并支持同网关多档位派生与切换。"""
    db_file = app_paths.get_workspace_db_file()
    db_file.parent.mkdir(parents=True, exist_ok=True)

    # 人工构造无 reasoning_effort 列的老版本 SQLite 数据库并写入旧记录
    conn = sqlite3.connect(str(db_file))
    try:
        conn.executescript(
            """
            CREATE TABLE model_profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'local',
                provider TEXT NOT NULL DEFAULT 'ollama',
                api_base TEXT NOT NULL,
                api_key TEXT NOT NULL DEFAULT '',
                model_name TEXT NOT NULL,
                context_profile TEXT NOT NULL DEFAULT 'auto',
                is_active INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            );
            """
        )
        conn.execute(
            """
            INSERT INTO model_profiles
                (id, name, mode, provider, api_base, api_key, model_name, context_profile, is_active, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy_prof_1",
                "历史旧档位",
                "local",
                "ollama",
                "http://127.0.0.1:11434/v1",
                "",
                "qwen2.5:7b",
                "compact",
                1,
                time.time() - 100,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # 访问 notes_store 触发自动迁移：老数据完整保留且默认 reasoning_effort='auto'
    migrated_list = notes_store.list_model_profiles()
    assert len(migrated_list) == 1
    assert migrated_list[0]["id"] == "legacy_prof_1"
    assert migrated_list[0]["name"] == "历史旧档位"
    assert migrated_list[0]["reasoning_effort"] == "auto"

    # 通过 Web API 为同一 Cockpit 网关保存低/中/高三个档位，其中中/高档通过 source_profile_id 继承原密钥
    client = TestClient(web_app.app)
    gateway_key = "sk-synthetic-cockpit-multi-11223344"

    p_low = client.post(
        "/api/model_profiles",
        json={
            "name": "Cockpit · gpt-6.0 [低档]",
            "mode": "cloud_global",
            "provider": "open_gateway",
            "api_base": "http://localhost:53872/v1",
            "api_key": gateway_key,
            "model_name": "gpt-6.0",
            "reasoning_effort": "low",
            "activate": True,
        },
    ).json()["profile"]
    assert p_low["reasoning_effort"] == "low"
    assert p_low["has_api_key"] is True

    p_med = client.post(
        "/api/model_profiles",
        json={
            "id": "",
            "source_profile_id": p_low["id"],
            "name": "Cockpit · gpt-6.2 [中档]",
            "mode": "cloud_global",
            "provider": "open_gateway",
            "api_base": "http://localhost:53872/v1",
            "api_key": "__KEEP__",
            "model_name": "gpt-6.2",
            "reasoning_effort": "medium",
            "activate": True,
        },
    ).json()["profile"]
    assert p_med["id"] != p_low["id"]
    assert p_med["reasoning_effort"] == "medium"
    assert p_med["has_api_key"] is True
    assert p_med["api_key_masked"] == p_low["api_key_masked"]

    p_high = client.post(
        "/api/model_profiles",
        json={
            "id": "",
            "source_profile_id": p_med["id"],
            "name": "Cockpit · gpt-6.3 [高档]",
            "mode": "cloud_global",
            "provider": "open_gateway",
            "api_base": "http://localhost:53872/v1",
            "api_key": "__KEEP__",
            "model_name": "gpt-6.3",
            "reasoning_effort": "high",
            "activate": True,
        },
    ).json()["profile"]
    assert p_high["reasoning_effort"] == "high"
    assert p_high["has_api_key"] is True

    # 确认全部 4 个档位（1 旧 + 3 新）都完好保留且零明文密钥泄露
    all_profs_resp = client.get("/api/model_profiles")
    assert all_profs_resp.status_code == 200
    assert gateway_key not in all_profs_resp.text
    profs = all_profs_resp.json()["profiles"]
    assert len(profs) == 4
    by_id = {p["id"]: p for p in profs}
    assert by_id["legacy_prof_1"]["reasoning_effort"] == "auto"
    assert by_id[p_low["id"]]["reasoning_effort"] == "low"
    assert by_id[p_med["id"]]["reasoning_effort"] == "medium"
    assert by_id[p_high["id"]]["reasoning_effort"] == "high"

    # 快速切换回低档 -> system_info 与 config.ini 立即同步
    r_sw = client.post(f"/api/model_profiles/{p_low['id']}/activate")
    assert r_sw.status_code == 200
    sys_info = client.get("/api/system_info").json()
    assert sys_info["ai_model"]["model_name"] == "gpt-6.0"
    assert sys_info["ai_model"]["reasoning_effort"] == "low"

    # 再切换至高档
    r_sw2 = client.post(f"/api/model_profiles/{p_high['id']}/activate")
    assert r_sw2.status_code == 200
    sys_info2 = client.get("/api/system_info").json()
    assert sys_info2["ai_model"]["model_name"] == "gpt-6.3"
    assert sys_info2["ai_model"]["reasoning_effort"] == "high"
    assert notes_store.get_model_profile(p_high["id"], include_secret=True)["api_key"] == gateway_key
