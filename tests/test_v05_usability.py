"""Synthetic, offline v0.5 migration, export and classification checks."""
import json
import re

import pytest
from fastapi.testclient import TestClient

import app_paths
import backup_restore
import config_io
import exporter
import indexer
import model_adapter
import web_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("STARSKY_DATA_DIR", str(tmp_path))
    app_paths.ensure_config_exists()
    web_app._CATALOG_CACHE.clear()
    monkeypatch.setattr(model_adapter, "stream_chat", lambda *a, **k: pytest.fail("unexpected model call"))
    return TestClient(web_app.app)


def turns(n):
    return [{"query": f"问题{i}", "answer": f"修改后{i} [1]", "edited": True,
             "citations": [{"file_name": f"来源{i}.md", "location": f"页{i}", "content": f"摘录{i}"}]}
            for i in range(1, n + 1)]


def test_restart_legacy_selection_conflict_and_deletion(client, tmp_path):
    path = app_paths.get_history_file()
    raw = json.dumps(turns(39))
    path.write_text(raw, encoding="utf8")
    old = client.get("/api/chats").json()
    assert old["turns"] == turns(39) and path.read_text(encoding="utf8") == raw

    def change(previous, op, **kwargs):
        response = client.post("/api/chats", json={"revision": previous["revision"], "op": op, **kwargs})
        assert response.status_code == 200
        return response.json()

    blank = change(old, "select", id="")
    assert blank["turns"] == []
    second = change(blank, "save", turns=[{"query": "独立对话", "answer": "仅第二段"}])
    assert len(second["sessions"]) == 2
    assert client.post("/api/chats", json={"revision": old["revision"], "op": "clear", "confirm": True}).status_code == 409
    assert client.post("/api/history", json=[]).status_code == 409
    assert client.delete("/api/history").status_code == 405
    assert client.get("/api/chats/legacy").json()["turns"] == turns(39)
    assert client.get("/api/chats").json() == second
    active = change(second, "select", id=old["active"])
    assert TestClient(web_app.app).get("/api/chats").json()["turns"] == turns(39)
    assert client.post("/api/chats", json={"revision": active["revision"], "op": "save",
                       "id": active["active"], "turns": turns(30)}).status_code == 422
    snapshot = backup_restore.create_backup(data_dir=tmp_path)
    assert snapshot["manifest"]["counts"]["chat_turns"] == 40
    single = change(active, "delete", id=second["active"])
    assert single["turns"] == turns(39)
    assert client.post("/api/chats", json={"revision": single["revision"], "op": "clear"}).status_code == 422
    assert change(single, "clear", confirm=True)["sessions"] == []
    backup_restore.restore_backup(snapshot["filename"], data_dir=tmp_path)
    assert client.get("/api/chats").json() == active


def test_damaged_history_never_overwritten(client):
    path = app_paths.get_history_file()
    path.write_bytes(b'{"broken":')
    assert client.get("/api/chats").status_code == 409
    assert client.post("/api/chats", json={"revision": "empty", "op": "save", "turns": turns(2)}).status_code == 409
    assert path.read_bytes() == b'{"broken":'


@pytest.mark.parametrize("count", [1, 3, 41])
def test_exports_escape_and_keep_each_source(count):
    unsafe = '<script>alert(1)</script> ![img](https://example.invalid/pixel)'
    history = turns(count)
    history[0]["answer"] += unsafe
    for data in [
        {"kind": "conversation", "turns": history},
        {"kind": "notes", "items": [{"title": f"便签{i}", "content": unsafe} for i in range(count)]},
    ]:
        page = exporter.export_html(data)[1].decode()
        md = exporter.export_markdown(data)[1].decode()
        assert "<script" not in page + md and "![" not in md
        assert not re.search(r'<(?:img|iframe|script)|(?:src|href)="https?://', page)
        if data["kind"] == "conversation":
            for i in range(1, count + 1):
                assert f'href="#turn-{i}-cite-1"' in page and f'id="turn-{i}-cite-1"' in page
                for value in (f"修改后{i}", f"来源{i}.md", f"摘录{i}"):
                    assert value in page and value in md
        else:
            assert page.count("便签贴合集") >= 1
            assert page.count("alert(1)") == md.count("alert(1)") == count


def test_bounded_catalog_and_user_confirmed_topics(client, tmp_path, monkeypatch):
    docs = tmp_path / "kb"
    docs.mkdir()
    config_io.upsert_source(app_paths.get_config_file(), str(docs))
    target = docs / "店铺运营.md"
    target.write_text("PRIVATE_BODY", encoding="utf8")
    (docs / "家庭日记.txt").write_text("text", encoding="utf8")
    (docs / "picture.jpg").write_bytes(b"synthetic")
    assert indexer.build_index(enable_vector=False)[0]
    db = indexer.init_sqlite_db(app_paths.get_db_file())
    db.executemany("INSERT INTO files(file_path,file_name,category,ext,mtime,size,sha256,chunk_count,updated_at) "
                   "VALUES(?,?,?,?,0,0,'',0,0)",
                   [(str(docs / f"{i}.md"), f"店铺{i}.md", "店铺", "md") for i in range(1510)])
    db.commit()
    db.close()
    cat = client.get("/api/catalog").json()
    assert cat["total_files"] == 1512 and cat["displayed_files"] == 1500 and cat["truncated"]
    assert sum(len(t["files"]) for t in cat["topics"]) == sum(len(t["scope_paths"]) for t in cat["topics"]) == 1500
    last = client.get("/api/catalog?page=2").json()
    assert last["displayed_files"] == 12 and last["page"] == last["pages"] == 2
    assert len({path for page in [cat, last] for t in page["topics"] for path in t["scope_paths"]}) == 1512
    one = client.get("/api/catalog?ext=txt").json()
    assert not one["truncated"] and one["topics"][0]["id"] == "personal"

    def request(op, **kwargs):
        return client.post("/api/topics", json={"op": op, "source": str(target), **kwargs})

    settings = dict(mode="cloud_global", model_name="mock", api_base="https://example.invalid", strict_offline=False)
    monkeypatch.setattr(model_adapter, "load_model_settings", lambda: settings)
    preview = request("preview").json()
    assert preview["default"] == "ops"
    args = {"target": preview["target"], "name": target.name}
    assert request("suggest", **args).status_code == 409
    assert request("suggest", name=target.name, target={}, confirmed=True).status_code == 409
    settings["strict_offline"] = True
    assert request("suggest", **args, confirmed=True).status_code == 403
    settings["strict_offline"] = False

    def mock(settings, messages, **kw):
        assert messages[-1]["content"] == target.name
        assert "PRIVATE_BODY" not in str(messages) and str(docs) not in str(messages)
        yield {"type": "token", "content": "personal"}

    monkeypatch.setattr(model_adapter, "stream_chat", mock)
    assert request("suggest", confirmed=True, **args).json()["topic"] == "personal"
    assert request("preview").json()["topic"] == ""
    assert request("save", topic="ads").is_success
    assert any(str(target) in t["scope_paths"] for t in client.get("/api/catalog").json()["topics"] if t["id"] == "ads")
    assert request("save", topic="").is_success
    assert target.read_text(encoding="utf8") == "PRIVATE_BODY"
    monkeypatch.setattr(web_app.security_utils, "open_file_location", lambda path: (path == target, "mock"))
    assert client.post("/api/open_location", json={"path": str(target)}).is_success
    target.unlink()
    assert "不存在" in client.post("/api/open_location", json={"path": str(target)}).json()["message"]
