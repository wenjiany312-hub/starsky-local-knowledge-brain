"""Synthetic search and restart regression checks."""
import asyncio
import sqlite3
import threading

import httpx
import pytest


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("STARSKY_DATA_DIR", str(tmp_path))
    import web_app
    monkeypatch.setattr(web_app, "engine", web_app.KnowledgeEngine(auto_load=False))
    return web_app


def test_health_during_search(service, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow(**kwargs):
        started.set()
        assert release.wait(3)
        return {"results": []}

    monkeypatch.setattr(service.engine, "search_local", slow)

    async def run():
        transport = httpx.ASGITransport(app=service.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            payload = {"query": "蓝海选品", "dedupe_by_file": True, "top_k": 18}
            task = asyncio.create_task(client.post("/api/search", json=payload))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                assert (await client.get("/api/health")).json()["ok"]
                assert not task.done()
                assert (await client.post("/api/search", json=payload)).status_code == 503
            finally:
                release.set()
                assert (await task).status_code == 200

    asyncio.run(run())


@pytest.mark.parametrize("error", [sqlite3.OperationalError("private"), MemoryError("private")])
def test_search_errors(service, monkeypatch, error):
    from fastapi.testclient import TestClient

    def fail(**kwargs):
        raise error

    monkeypatch.setattr(service.engine, "search_local", fail)
    client = TestClient(service.app, raise_server_exceptions=False)
    response = client.post("/api/search", json={"query": "蓝海选品"})
    assert response.status_code == 503
    assert response.json()["detail"] and "private" not in response.text
    assert client.get("/api/health").json()["ok"]


def test_sqlite_only_large_index(service, tmp_path, monkeypatch):
    import app_paths
    import indexer
    import numpy as np

    source = tmp_path / "sample.txt"
    source.write_text("蓝海选品", encoding="utf8")
    monkeypatch.setattr(indexer, "chunk_segments", lambda *a, **kw: [("1", "蓝海选品")] * 50001)
    monkeypatch.setattr(indexer, "tokenize_for_fts", lambda text: "蓝海 海选 选品")
    events = []
    ok, message = indexer.build_index(lambda *e: events.append(e), enable_vector=False, retry_files=[str(source)])
    assert ok, message
    assert events[-1][-1]["chunks"] == 50001
    app_paths.get_docs_file().write_text('[{"content":"obsolete"}]', encoding="utf8")
    np.save(app_paths.get_vectors_file(), np.ones((1, 4)))
    monkeypatch.setattr(np, "load", lambda *a, **kw: pytest.fail("stale vectors loaded"))
    assert not service.engine.get_index_stats()["vector_ready"]
    result = service.engine.search_local("蓝海选品", top_k=18, dedupe_by_file=True)
    assert len(result["results"]) == 1
    assert not service.engine.documents


def test_invalid_db_is_not_empty_results(service):
    import app_paths
    from fastapi.testclient import TestClient

    db = app_paths.get_db_file()
    db.parent.mkdir(exist_ok=True)
    db.write_bytes(b"invalid database" * 100)
    client = TestClient(service.app)
    assert client.post("/api/search", json={"query": "蓝海选品"}).status_code == 503
    assert db.read_bytes() == b"invalid database" * 100


def test_restart_spawn_failure_keeps_runtime(service, monkeypatch):
    import launcher_service
    import updater

    calls = []
    monkeypatch.delenv("STARSKY_DISABLE_SHUTDOWN", raising=False)
    monkeypatch.setattr(updater.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(updater.os, "kill", lambda *a: calls.append("kill"))
    monkeypatch.setattr(launcher_service, "cleanup_runtime_info", lambda **k: calls.append("cleanup"))
    updater.schedule_self_restart(8000, delay_sec=0.2)
    assert not calls


def test_ui_disconnect_and_restart(service):
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for browser logic")
    html = service.INDEX_HTML_PATH.read_text(encoding="utf-8")
    api = html[html.index("async function localServicePid"):html.index("async function refreshSystemInfo")]
    restart = html[html.index("async function pollAndReloadAfterRestart"):html.index("async function applyUpdateAndRestartUI")]
    script = api + restart + r"""
const assert = require('node:assert/strict');
const http = require('node:http');
const nativeFetch = global.fetch;
let healthy = true;
const health = pid => ({ok:true, app:"starsky-knowledge-brain", pid});
const server = http.createServer((req, res) => {
  if (req.url === '/api/health' && healthy) return res.end(JSON.stringify(health(7)));
  req.socket.destroy();
});
(async () => {
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  try {
    const base = "http://127.0.0.1:" + server.address().port;
    global.fetch = (url, opts) => nativeFetch(base + url, opts);
    await assert.rejects(apiJson("/api/search", {method:"POST"}), /当前可达/);
    healthy = false;
    await assert.rejects(apiJson("/api/search", {method:"POST"}), /原启动图标/);
  } finally {
    server.close();
  }

  let elapsed = 0, reloads = 0, toast = "";
  global.$ = () => ({classList:{add(){}, remove(){}}});
  global.window = {location:{reload(){ reloads++; }}};
  global.showToast = text => { toast = text; };
  Date.now = () => elapsed;
  global.setTimeout = (cb, ms) => { if (ms === 800) { elapsed += ms; cb(); } };
  global.fetch = async () => ({ok:true, json:async () => health(7)});
  await pollAndReloadAfterRestart(7, false);
  assert.equal(reloads, 0);
  assert.match(toast, /原启动图标/);
  const responses = [health(7), {ok:true, app:"other", pid:8}, health(9)];
  global.fetch = async () => ({ok:true, json:async () => responses.shift()});
  await pollAndReloadAfterRestart(7, false);
  assert.equal(responses.length, 0);
  assert.equal(reloads, 1);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
    subprocess.run([node, "-"], input=script.encode("utf-8"), check=True, timeout=20)


def test_restart_port_fallback_opens_only_new_address(service, monkeypatch):
    import launcher_service as launcher

    opened = []
    monkeypatch.setattr(launcher, "is_pid_alive", lambda pid: False)
    monkeypatch.setattr(launcher, "is_port_in_use", lambda port: False)
    monkeypatch.setattr(launcher, "is_no_gui", lambda: False)
    monkeypatch.setattr(launcher, "open_browser_when_ready", opened.append)
    monkeypatch.setattr(launcher, "find_existing_healthy_instance", lambda: None)
    monkeypatch.setattr(launcher.atexit, "register", lambda f: None)
    monkeypatch.setattr(launcher.signal, "signal", lambda *args: None)
    monkeypatch.setattr(launcher.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(service.uvicorn, "run", lambda *a, **k: None)
    for port in (8000, 8001):
        monkeypatch.setattr(launcher, "pick_available_port", lambda preferred: port)
        assert launcher.main(["--port", "8000", "--wait-pid", "123"]) == 0
    assert opened == ["http://127.0.0.1:8001"]


def test_health_and_history_during_model_check(service, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow(_settings):
        started.set()
        assert release.wait(5)
        return {"ok": True}

    monkeypatch.setattr(service.model_adapter, "test_connection", slow)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app), base_url="http://test") as client:
            pending = asyncio.create_task(client.post("/api/models/test", json={}))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                assert (await client.get("/api/health")).json()["version"] == service.updater.APP_VERSION
                assert (await client.get("/api/tasks")).json()["tasks"] == []
                assert not pending.done()
            finally:
                release.set()
                assert (await pending).is_success

    asyncio.run(run())


def test_lost_ack_manual_retry_never_overwrites(service):
    from fastapi.testclient import TestClient

    client = TestClient(service.app)
    note = {"id": "retry-note", "content": "草稿"}
    first = client.post("/api/notes", json=note).json()["note"]
    assert client.post("/api/notes", json=note).json()["note"] == first
    assert client.post("/api/notes", json=dict(note, content="变更")).status_code == 409
    assert client.get("/api/notes").json()["notes"] == [first]
    chat = {"revision": "empty", "op": "save_task", "id": "", "receipt": "a" * 32,
            "turns": [{"query": "问题", "answer": "结果"}]}
    saved = client.post("/api/chats", json=chat).json()
    assert client.post("/api/chats", json=chat).json() == saved
    assert client.post("/api/chats", json=dict(chat, turns=[{"query": "其他"}])).status_code == 409
    assert len(client.get("/api/chats").json()["sessions"]) == 1


def test_launcher_waits_for_startup_and_checks_identity(service, monkeypatch, tmp_path):
    import launcher_service as launcher

    path = tmp_path / "runtime.json"
    launcher.write_runtime_info(123, 49111, "http://127.0.0.1:49111", path)
    probes = []

    def delayed(_url, timeout, expected_pid):
        probes.append(expected_pid)
        return len(probes) == 3

    monkeypatch.setattr(launcher, "probe_healthy_instance", delayed)
    monkeypatch.setattr(launcher, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(launcher.time, "sleep", lambda _: None)
    assert launcher.find_existing_healthy_instance(path)["pid"] == 123
    assert probes == [123, 123, 123]
    monkeypatch.setattr(launcher, "is_port_in_use", lambda port: True)
    with pytest.raises(RuntimeError, match="未重复启动"):
        launcher.find_existing_healthy_instance(path)
    assert launcher.read_runtime_info(path)["pid"] == 123


def test_restart_uses_bound_socket_not_runtime_or_host(service, monkeypatch):
    import launcher_service as launcher
    from fastapi.testclient import TestClient

    monkeypatch.setattr(launcher, "read_runtime_info", lambda: {"port": 3333})
    monkeypatch.setattr(service.updater, "schedule_self_restart", lambda port, delay_sec: {"port": port})
    client = TestClient(service.app, base_url="http://127.0.0.1:49114")
    for endpoint in ["/api/update/restart", "/api/system_info"]:
        response = client.request("POST" if "restart" in endpoint else "GET", endpoint,
                                  headers={"host": "127.0.0.1:9999"})
        assert response.json()["port"] == 49114
