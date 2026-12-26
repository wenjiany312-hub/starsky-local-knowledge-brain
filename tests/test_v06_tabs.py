"""Synthetic task/history migration, parallel search and posting-list pagination."""
import asyncio
import json
import sqlite3
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import app_paths
import indexer
import notes_store
import web_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("STARSKY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web_app, "engine", web_app.KnowledgeEngine(auto_load=False))
    app_paths.ensure_config_exists()
    return TestClient(web_app.app)


def corpus(root, count, duplicate):
    db = indexer.init_sqlite_db(app_paths.get_db_file())
    try:
        for i in range(count):
            name = f"{i:03}.txt"
            source = str(root / ("a" if i % 2 else "b") / name)
            n = duplicate if i == 0 else 1
            db.execute("INSERT INTO files VALUES(?,?,?,?,0,0,'',?,'indexed','',0)", (source, name, "demo", "txt", n))
            for j in range(n):
                row = db.execute("INSERT INTO chunks(file_path,file_name,category,location,chunk_index,content) "
                                 "VALUES(?,?,'demo','test',?,'9810 test')", (source, name, j))
                db.execute("INSERT INTO chunks_fts(rowid,search_tokens,file_name) VALUES(?,'9810 test',?)",
                           (row.lastrowid, name))
        db.commit()
    finally:
        db.close()


def browse(client, **overrides):
    body = {"query": "9810", "browse": True, "top_k": 18, "task_id": "task-A", **overrides}
    results = []
    while True:
        data = client.post("/api/search", json=body).json()
        results += data["results"]
        assert len(data["results"]) <= 18
        if not data["cursor"]:
            break
        assert len(data["results"]) == 18
        body["cursor"] = data["cursor"]
    assert [r["rank"] for r in results] == list(range(1, len(results) + 1))
    return results


@pytest.mark.parametrize("count", [0, 6, 18, 19, 47])
def test_result_pages(client, tmp_path, count):
    corpus(tmp_path, count, 600)
    hits = browse(client)
    assert len(hits) == len({r["source"] for r in hits}) == count
    history = client.get("/api/search/history").json()["history"]
    assert len(history) == 1 and history[0]["task_id"] == "task-A"
    assert history[0]["hit_count"] == min(18, count)
    assert hits == browse(client)
    scoped = browse(client, scope_paths=[str(tmp_path / "a")])
    assert len(scoped) == count // 2
    assert all(r["source"].startswith(str(tmp_path / "a")) for r in scoped)


def test_chunk_paging_and_changed_scope(client, tmp_path):
    corpus(tmp_path, 22, 23)
    rows = browse(client, dedupe_by_file=False)
    assert len(rows) == len({r["chunk_id"] for r in rows}) == 44
    body = dict(query="9810", top_k=18, browse=True)
    cursor = client.post("/api/search", json=body).json()["cursor"]
    assert client.post("/api/search", json=dict(body, cursor=cursor, scope_paths=["invalid"])).status_code == 409


def test_history_upgrade_filters_and_separate_clear(client, tmp_path):
    path = app_paths.get_workspace_db_file()
    path.parent.mkdir(exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE search_history(id TEXT PRIMARY KEY,query TEXT,mode TEXT,scope_summary TEXT,
                hit_count INTEGER,search_ms REAL,category TEXT,starred INTEGER,created_at REAL)""")
    db.executemany("INSERT INTO search_history VALUES(?,?,?,'',0,0,'默认',0,?)",
                   [(str(i), f"搜索{i}", "search", time.time()) for i in range(205)] +
                   [("old", "提问", "ai", time.time())])
    db.commit()
    db.close()
    assert len(client.get("/api/search/history?mode=search&limit=200&offset=200").json()["history"]) == 5
    for _ in range(2):
        assert client.post("/api/search", json={"query": "9810", "scope_paths": ["A"], "browse": True}).is_success
    day = time.strftime("%Y-%m-%d")
    records = client.get("/api/search/history", params={"mode":"search", "day":day, "q":"9810"}).json()["history"]
    assert len(records) == 2 and records[0]["id"] != records[1]["id"]
    assert client.get("/api/search/history/" + records[0]["id"]).json()["scope_paths"] == ["A"]
    assert not client.get("/api/search/history?day=2001-01-01").json()["history"]
    assert client.delete("/api/search/history/" + records[0]["id"]).is_success
    assert client.delete("/api/search/history?mode=search").json()["deleted"] == 206
    assert client.get("/api/search/history").json()["history"][0]["id"] == "old"


def test_tasks_close_restore_conflict_chat_isolation(client):
    def change(op, cid="", turns=None):
        revision = client.get("/api/chats").json()["revision"]
        data = client.post("/api/chats", json={"op": op, "revision": revision, "id": cid, "turns": turns})
        assert data.is_success
        return data.json()["active"]

    a = [{"query":"选品", "answer":"A", "citations":[{"file_name":"A.md"}]}]
    b = [{"query":"9810", "answer":"B"}]
    ca = change("save_task", turns=a)
    cb = change("save_task", turns=b)
    assert change("save_task", ca, a + [{"query":"跟进","answer":"AA"}]) == ca
    assert client.get("/api/chats/" + cb).json()["turns"] == b
    snap = dict(title="9810", chatId=cb, scopePaths=["path"], selectedResultIds=["id"], prompt="draft")
    body = dict(version=0, snapshot=snap)
    assert client.post("/api/tasks/b", json=body).json()["version"] == 1
    assert client.post("/api/tasks/b", json=body).status_code == 409
    assert client.post("/api/tasks/b", json=dict(body, version=1, closed=True)).is_success
    restarted = TestClient(web_app.app)
    assert restarted.get("/api/tasks").json()["tasks"][0]["closed"] == 1
    assert restarted.get("/api/tasks/b").json()["snapshot"] == snap
    assert restarted.post("/api/tasks/b", json=dict(body, version=2)).is_success
    client.post("/api/search", json={"query":"9810", "task_id":"b"})
    change("delete", ca)
    assert client.get("/api/search/history").json()["history"][0]["query"] == "9810"
    client.delete("/api/search/history?mode=search")
    assert client.get("/api/chats/" + cb).json()["turns"] == b


def test_parallel_submissions_and_failed_search(client, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def fake(**kw):
        if kw["query"] == "slow":
            started.set()
            assert release.wait(4)
        elif kw["query"] == "failure":
            raise sqlite3.OperationalError("fake")
        return {"query":kw["query"], "results":[]}

    monkeypatch.setattr(web_app.engine, "browse", fake)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app.app), base_url="http://test") as http:
            slow = asyncio.create_task(http.post("/api/search", json={"query":"slow","browse":True}))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                fast = await http.post("/api/search", json={"query":"fast","browse":True})
                assert fast.json()["query"] == "fast" and not slow.done()
            finally:
                release.set()
                assert (await slow).json()["query"] == "slow"

    asyncio.run(run())
    assert client.post("/api/search",json={"query":"failure","browse":True}).status_code == 503
    assert [(x["query"], x["status"]) for x in client.get("/api/search/history").json()["history"]] == [
        ("failure","failed"), ("fast","complete"), ("slow","complete")]
