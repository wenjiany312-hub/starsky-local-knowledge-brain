"""星空本地知识大脑 · 模型丝滑体验重构（三态验证/400降级/常用勾选/顶栏快切）与内置 GitHub 更新器端到端测试。"""
from __future__ import annotations

import http.server
import json
import socketserver
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

import app_paths
import config_io
import model_adapter
import notes_store
import updater
import web_app


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "ux_updater_data"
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


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return (res.stdout or "").strip()


def _create_bare_and_clone_repo(tmp_path: Path):
    """在 tmp_path 构建真实的本地 bare 远端仓 + 克隆工作仓 + 辅助推送仓。"""
    bare = tmp_path / "origin.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "-b", "main")

    seed = tmp_path / "seed_repo"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "tester@example.com")
    _git(seed, "config", "user.name", "Starsky Tester")
    (seed / "README.md").write_text("# Starsky Test Repo\n", encoding="utf-8")
    (seed / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.2.0"\n', encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "chore: initial commit")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-u", "origin", "main")

    work = tmp_path / "work_clone"
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    _git(work, "config", "user.email", "tester@example.com")
    _git(work, "config", "user.name", "Starsky Tester")
    return bare, seed, work


# ==============================================================================
# 模块 A：POST /api/models/verify_and_fetch 三态、HTTP 400 降级、绕过代理、零密钥泄露
# ==============================================================================


def test_verify_and_fetch_three_states_400_compat_proxy_bypass_and_no_leak(isolated_env, monkeypatch):
    """验证 connected / partial / failed 三态、max_tokens + reasoning_effort HTTP 400 智能降级、
    loopback 绕过系统代理与绝对零明文 Key 泄露。"""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")

    secret_key = "sk-synthetic-cockpit-verify-55667788"
    state_cfg: Dict[str, Any] = {
        "chat_mode": "ok",  # ok | compat_400 | reject_auth
        "models_fail": False,
        "seen_payloads": [],
    }

    class _MockGateway(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/v1/models":
                if state_cfg["models_fail"]:
                    err = json.dumps({"error": {"message": f"gateway down for {secret_key}"}}).encode("utf-8")
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                body = json.dumps(
                    {
                        "object": "list",
                        "data": [{"id": "gpt-6.2"}, {"id": "gpt-5.3-codex"}, {"id": "claude-sonnet-4-5"}],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            clen = int(self.headers.get("Content-Length", "0"))
            req_obj = json.loads(self.rfile.read(clen).decode("utf-8"))
            state_cfg["seen_payloads"].append(req_obj)

            mode = state_cfg["chat_mode"]
            if mode == "reject_auth":
                err = json.dumps({"error": {"message": f"Invalid key {secret_key}"}}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return

            if mode == "compat_400":
                if "max_tokens" in req_obj:
                    err = json.dumps(
                        {"error": {"message": "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."}}
                    ).encode("utf-8")
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                if "reasoning_effort" in req_obj:
                    err = json.dumps(
                        {"error": {"message": "Unrecognized request argument supplied: reasoning_effort"}}
                    ).encode("utf-8")
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return

            ok_body = json.dumps({"id": "cmpl_1", "choices": [{"message": {"role": "assistant", "content": "OK"}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(ok_body)))
            self.end_headers()
            self.wfile.write(ok_body)

        def log_message(self, fmt, *args):
            pass

    srv, port = _start_mock_server(_MockGateway)
    try:
        client = TestClient(web_app.app)
        api_base = f"http://localhost:{port}/v1"

        # 确认 cockpit_local 预设已内置且地址正确
        assert "cockpit_local" in model_adapter.PRESET_MAP
        assert model_adapter.PRESET_MAP["cockpit_local"]["api_base"] == "http://localhost:53872/v1"

        # 1) 绿灯 connected（正常握手 + reasoning_effort=medium）
        r1 = client.post(
            "/api/models/verify_and_fetch",
            json={
                "mode": "cloud_global",
                "provider": "cockpit_local",
                "api_base": api_base,
                "api_key": secret_key,
                "model_name": "gpt-6.2",
                "reasoning_effort": "medium",
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["status"] == "connected"
        assert d1["checked_model"] == "gpt-6.2"
        assert d1["count"] == 3
        assert "gpt-5.3-codex" in d1["models"]
        assert d1["latency_ms"] >= 0
        assert state_cfg["seen_payloads"][-1].get("reasoning_effort") == "medium"
        assert secret_key not in json.dumps(d1, ensure_ascii=False)

        # 2) HTTP 400 双重智能降级（max_tokens -> max_completion_tokens + 移除 reasoning_effort）
        state_cfg["seen_payloads"].clear()
        state_cfg["chat_mode"] = "compat_400"
        r_compat = client.post(
            "/api/models/verify_and_fetch",
            json={
                "mode": "cloud_global",
                "provider": "cockpit_local",
                "api_base": api_base,
                "api_key": secret_key,
                "model_name": "gpt-5.3-codex",
                "reasoning_effort": "high",
            },
        )
        assert r_compat.status_code == 200
        dc = r_compat.json()
        assert dc["ok"] is True
        assert dc["status"] == "connected"
        assert dc["compat_downgraded"] is True
        assert dc["reasoning_effort_supported"] is False
        assert len(state_cfg["seen_payloads"]) == 3
        assert "max_tokens" in state_cfg["seen_payloads"][0]
        assert "max_completion_tokens" in state_cfg["seen_payloads"][1]
        assert "reasoning_effort" not in state_cfg["seen_payloads"][2]
        assert secret_key not in json.dumps(dc, ensure_ascii=False)

        # 3) 黄灯 partial（/models 列表通，但对话握手 401 失败且不泄露明文 Key）
        state_cfg["chat_mode"] = "reject_auth"
        r_partial = client.post(
            "/api/models/verify_and_fetch",
            json={
                "mode": "cloud_global",
                "provider": "cockpit_local",
                "api_base": api_base,
                "api_key": secret_key,
                "model_name": "gpt-6.2",
            },
        )
        assert r_partial.status_code == 200
        dp = r_partial.json()
        assert dp["ok"] is False
        assert dp["status"] == "partial"
        assert dp["count"] == 3
        assert dp["list_ok"] is True
        assert dp["chat_ok"] is False
        assert secret_key not in json.dumps(dp, ensure_ascii=False)

        # 4) 红灯 failed（/models 失败且不泄露明文 Key）
        state_cfg["models_fail"] = True
        r_fail = client.post(
            "/api/models/verify_and_fetch",
            json={
                "mode": "cloud_global",
                "provider": "cockpit_local",
                "api_base": api_base,
                "api_key": secret_key,
                "model_name": "gpt-6.2",
            },
        )
        assert r_fail.status_code == 200
        df = r_fail.json()
        assert df["ok"] is False
        assert df["status"] == "failed"
        assert df["models"] == []
        assert secret_key not in json.dumps(df, ensure_ascii=False)

        # 5) 严格离线拦截外网地址
        r_off = client.post(
            "/api/models/verify_and_fetch",
            json={
                "mode": "cloud_global",
                "api_base": "https://api.openai.com/v1",
                "api_key": secret_key,
                "model_name": "gpt-4o-mini",
                "strict_offline": True,
            },
        )
        assert r_off.status_code == 403
        assert r_off.json()["status"] == "failed"
        assert "严格离线" in r_off.json()["message"]
    finally:
        srv.shutdown()
        srv.server_close()


# ==============================================================================
# 模块 A：400+ 模型勾选 enabled_models 持久化、老库幂等迁移与顶栏 quick_switch
# ==============================================================================


def test_legacy_migration_enabled_models_and_quick_switch(isolated_env):
    """验证老库无新列时的幂等迁移、400+ 模型精选勾选持久化、联通状态灯与主界面 quick_switch。"""
    db_file = app_paths.get_workspace_db_file()
    db_file.parent.mkdir(parents=True, exist_ok=True)

    # 人工构造旧版 model_profiles 表（无 enabled_models / last_check_* / reasoning_effort）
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
            VALUES ('old_p1', '老档位', 'local', 'ollama', 'http://127.0.0.1:11434/v1', '', 'qwen2.5:7b', 'compact', 1, ?)
            """,
            (time.time() - 50,),
        )
        conn.commit()
    finally:
        conn.close()

    migrated = notes_store.list_model_profiles()
    assert len(migrated) == 1
    assert migrated[0]["id"] == "old_p1"
    assert migrated[0]["enabled_models"] == []
    assert migrated[0]["last_check_status"] == ""

    client = TestClient(web_app.app)
    # 模拟从 420 个模型里精选勾选 4 个常用模型并保存
    picked_models = ["gpt-6.2", "gpt-5.3-codex", "claude-sonnet-4-5", "gemini-2.5-pro"]
    resp = client.post(
        "/api/model_profiles",
        json={
            "name": "本机聚合网关 · 常用池",
            "mode": "cloud_global",
            "provider": "cockpit_local",
            "api_base": "http://localhost:53872/v1",
            "api_key": "sk-synthetic-cockpit-pool-11223344",
            "model_name": "gpt-6.2",
            "reasoning_effort": "medium",
            "enabled_models": picked_models,
            "last_check_status": "connected",
            "last_check_ms": 215.5,
            "activate": True,
        },
    )
    assert resp.status_code == 200
    prof = resp.json()["profile"]
    assert prof["enabled_models"] == picked_models
    assert prof["last_check_status"] == "connected"
    assert prof["last_check_ms"] == 215.5
    assert prof["boundary"]["is_loopback"] is True
    assert prof["boundary"]["color"] == "orange"

    # system_info 自动带出 active_profile 的联通状态灯与常用模型列表
    si0 = client.get("/api/system_info").json()
    assert si0["ai_model"]["last_check_status"] == "connected"
    assert si0["ai_model"]["enabled_models"] == picked_models

    # 主界面顶栏 quick_switch：只切模型名
    r_sw1 = client.post(
        "/api/model_profiles/quick_switch",
        json={"profile_id": prof["id"], "model_name": "claude-sonnet-4-5"},
    )
    assert r_sw1.status_code == 200
    assert r_sw1.json()["profile"]["model_name"] == "claude-sonnet-4-5"
    assert r_sw1.json()["profile"]["reasoning_effort"] == "medium"
    assert r_sw1.json()["profile"]["enabled_models"] == picked_models

    # 主界面顶栏 quick_switch：只切思考强度 high
    r_sw2 = client.post(
        "/api/model_profiles/quick_switch",
        json={"reasoning_effort": "high"},
    )
    assert r_sw2.status_code == 200
    assert r_sw2.json()["profile"]["model_name"] == "claude-sonnet-4-5"
    assert r_sw2.json()["profile"]["reasoning_effort"] == "high"

    # 验证已同步持久化到 config.ini
    reloaded_cfg = model_adapter.load_model_settings(config_io.load_config(app_paths.get_config_file()))
    assert reloaded_cfg["model_name"] == "claude-sonnet-4-5"
    assert reloaded_cfg["reasoning_effort"] == "high"


# ==============================================================================
# 模块 B：updater.py 真实本地 bare Git 仓库全链路测试
# ==============================================================================


def test_updater_bare_git_check_apply_data_safety_dirty_offline_rollback_and_token_redaction(
    isolated_env, tmp_path
):
    """覆盖内置 GitHub 更新器的全部 7 项核心安全与功能场景。"""
    bare, seed, work = _create_bare_and_clone_repo(tmp_path)

    # 在外部独立 STARSKY_DATA_DIR 写入用户配置和便签，验证更新全程零触碰
    cfg_file = app_paths.get_config_file()
    model_adapter.save_model_settings(
        {
            "mode": "local",
            "provider": "ollama",
            "api_base": "http://127.0.0.1:11434/v1",
            "model_name": "qwen2.5:7b",
        },
        cfg_path=cfg_file,
    )
    created_note = notes_store.create_note({"title": "用户珍贵便签", "content": "绝对不能在更新后丢失"})

    # 1) 无更新时 check_for_updates 返回 has_update=False
    chk0 = updater.check_for_updates(strict_offline=False, repo_dir=work)
    assert chk0["ok"] is True
    assert chk0["git_available"] is True
    assert chk0["has_update"] is False
    assert chk0["behind_count"] == 0
    assert chk0["commits"] == []

    # 2) 向 bare 远端推送 2 条新 commit -> check_for_updates 精准识别 behind_count=2
    (seed / "feature_a.txt").write_text("hello A\n", encoding="utf-8")
    _git(seed, "add", "feature_a.txt")
    _git(seed, "commit", "-m", "feat: add feature A")
    (seed / "feature_b.txt").write_text("hello B\n", encoding="utf-8")
    _git(seed, "add", "feature_b.txt")
    _git(seed, "commit", "-m", "feat: add feature B")
    _git(seed, "push", "origin", "main")

    chk2 = updater.check_for_updates(strict_offline=False, repo_dir=work)
    assert chk2["ok"] is True
    assert chk2["has_update"] is True
    assert chk2["behind_count"] == 2
    assert len(chk2["commits"]) == 2
    assert any("add feature B" in c for c in chk2["commits"])

    # 3) strict_offline=True 硬拦截 check_for_updates 与 apply_update
    chk_off = updater.check_for_updates(strict_offline=True, repo_dir=work)
    assert chk_off["ok"] is False
    assert chk_off["blocked_offline"] is True
    assert "严格离线" in chk_off["message"]

    app_off = updater.apply_update(strict_offline=True, repo_dir=work)
    assert app_off["ok"] is False
    assert app_off["blocked_offline"] is True
    assert app_off["updated"] is False

    # 4) 存在本地脏文件时 apply_update 安全拒绝不覆盖
    dirty_file = work / "local_uncommitted.txt"
    dirty_file.write_text("user temp work", encoding="utf-8")
    app_dirty = updater.apply_update(strict_offline=False, repo_dir=work)
    assert app_dirty["ok"] is False
    assert app_dirty["dirty"] is True
    assert app_dirty["updated"] is False
    assert dirty_file.exists()
    dirty_file.unlink()

    # 5) 干净工作区 apply_update 成功快进更新，且外部用户数据目录完好无损
    res_ok = updater.apply_update(strict_offline=False, repo_dir=work, run_sync=True)
    assert res_ok["ok"] is True
    assert res_ok["updated"] is True
    assert res_ok["needs_restart"] is True
    assert res_ok["before_commit"] != res_ok["after_commit"]
    assert len(res_ok["commits_applied"]) == 2
    assert (work / "feature_a.txt").exists()
    assert (work / "feature_b.txt").exists()

    # 验证用户配置与便签完好无损
    assert model_adapter.load_model_settings(config_io.load_config(cfg_file))["model_name"] == "qwen2.5:7b"
    all_notes = notes_store.list_notes()
    assert any(n["id"] == created_note["id"] and n["title"] == "用户珍贵便签" for n in all_notes)

    # 6) 模拟依赖同步失败 -> 自动 git reset --hard <before_commit> 回退成功
    before_rollback_full = _git(work, "rev-parse", "HEAD")
    (seed / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.2.1"\n', encoding="utf-8")
    _git(seed, "add", "pyproject.toml")
    _git(seed, "commit", "-m", "chore: bump dep")
    _git(seed, "push", "origin", "main")

    def _failing_sync(_repo: Path):
        return False, "synthetic uv sync error"

    res_rb = updater.apply_update(
        strict_offline=False,
        repo_dir=work,
        run_sync=True,
        sync_runner=_failing_sync,
    )
    assert res_rb["ok"] is False
    assert res_rb["updated"] is False
    assert res_rb["rolled_back"] is True
    assert _git(work, "rev-parse", "HEAD") == before_rollback_full
    assert 'version = "0.2.0"' in (work / "pyproject.toml").read_text(encoding="utf-8")

    # 7) 远端 URL 含内嵌 token 时严格脱敏不泄露
    fake_tok = "ghp_syntheticTokenSecret9876543210abc"
    raw_secret_url = f"https://{fake_tok}@github.com/starsky-org/starsky-local-knowledge-brain.git"
    sanitized = updater.sanitize_remote_url(raw_secret_url)
    assert sanitized == "https://github.com/starsky-org/starsky-local-knowledge-brain"
    assert fake_tok not in sanitized

    _git(work, "remote", "set-url", "origin", raw_secret_url)
    info_redacted = updater.get_version_info(repo_dir=work)
    assert fake_tok not in json.dumps(info_redacted, ensure_ascii=False)
    assert info_redacted["remote_url"] == "https://github.com/starsky-org/starsky-local-knowledge-brain"

    # 8) 非 Git 目录（如 ZIP 解压包）优雅提示不崩溃
    non_git_dir = tmp_path / "zip_unpacked"
    non_git_dir.mkdir()
    chk_ng = updater.check_for_updates(strict_offline=False, repo_dir=non_git_dir)
    assert chk_ng["ok"] is False
    assert chk_ng["git_available"] is False
    assert "Git" in chk_ng["message"]


def test_update_web_api_strict_offline_and_restart_simulation(isolated_env):
    """验证 /api/update/info、/api/update/check（严格离线拦截）与 /api/update/restart 模拟模式。"""
    client = TestClient(web_app.app)

    r_info = client.get("/api/update/info")
    assert r_info.status_code == 200
    info = r_info.json()
    assert info["app_version"] == updater.APP_VERSION
    assert "strict_offline" in info

    # 开启严格离线 -> /api/update/check 和 /api/update/apply 返回 403
    model_adapter.save_model_settings({"strict_offline": True}, cfg_path=app_paths.get_config_file())
    r_chk = client.post("/api/update/check")
    assert r_chk.status_code == 403
    assert r_chk.json()["blocked_offline"] is True

    r_app = client.post("/api/update/apply")
    assert r_app.status_code == 403
    assert r_app.json()["blocked_offline"] is True

    # 重启接口在测试模式安全返回 simulated=True
    r_rst = client.post("/api/update/restart")
    assert r_rst.status_code == 200
    rst = r_rst.json()
    assert rst["ok"] is True
    assert rst["restarting"] is True
    assert rst["simulated"] is True
