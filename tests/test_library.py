"""Batch 2 integration checks on disposable, authenticated libraries."""
import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from app.database import connect_db
from app.services.conversations import add_message, create_conversation
from app.services.documents import DuplicateDocumentError, ingest_document
from tests.conftest import login_client


@pytest.fixture
def headers(client):
    return {"X-CSRF-Token": login_client(client)}


def test_library_pages_and_inspection(client, headers, app_config, app):
    with closing(connect_db(app_config.db_path)) as db:
        first = ingest_document(db, filename="Ångstrom.md", title="Archived",
                                raw_bytes=b"oldest " + b"a" * 4050)
        for i in range(100):
            ingest_document(db, filename="same.txt", raw_bytes=f"record {i}".encode())
        for i in range(51):
            create_conversation(db, 1, f"Thread {i:02d}")
    docs = client.get("/api/documents?page=2").json
    assert docs["total"] == 101 and [d["id"] for d in docs["documents"]] == [first.id]
    assert client.get("/api/documents?q=ång").json["matches"] == 1
    assert client.get("/api/documents?q=ARCH").json["matches"] == 1
    url = f"/api/documents/{first.id}"
    assert app.test_client().get(url).status_code == 401
    assert client.get(url).json["text"] + client.get(url+"?page=2").json["text"] == "oldest " + "a"*4050
    chats = client.get("/api/conversations?page=2").json
    cid = chats["conversations"][0]["id"]
    assert chats["total"] == 51 and chats["conversations"][0]["title"] == "Thread 00"
    chat = f"/api/conversations/{cid}"
    assert client.patch(chat, json={"title": "New"}).status_code == 403
    assert client.patch(chat, headers=headers, json={"title": "New & Old"}).status_code == 200
    assert client.get("/api/conversations?q=new").json["matches"] == 1
    html = client.get(f"/?dpage=6&cpage=3&conversation_id={cid}").text
    assert "New &amp; Old" in html and "scope-toggle-btn" in html and "All documents" in html
    assert f'data-doc-id="{first.id}"' in html and 'data-doc-id="101"' not in html
    hit = client.post("/api/search", headers=headers,
                      json={"question": "oldest", "conversation_id": cid, "document_id": first.id})
    assert hit.json["sources"][0]["document_id"] == first.id
    assert client.delete(url, headers=headers).status_code == 200
    assert client.get("/api/documents?page=2").json["page"] == 1
    assert client.delete(chat, headers=headers).status_code == 200
    assert client.get("/api/conversations?page=2").json["page"] == 1


def test_history_cursor_with_intervening_insert(client, headers, app_config):
    with closing(connect_db(app_config.db_path)) as db:
        cid = create_conversation(db, 1).id
        def write(i):
            return add_message(db, user_id=1, conversation_id=cid, role="user",
                               mode="question", content=str(i))
        ids = [write(i) for i in range(405)]
        url = f"/api/conversations/{cid}"
        page = client.get(url).json
        write(406)
        seen = []
        for count in (205, 5, 0):
            assert page["omitted_messages"] == count
            seen = [m["id"] for m in page["messages"]] + seen
            page = client.get(f"{url}?before={seen[0]}").json
        assert seen == ids and not page["messages"]


def test_duplicate_race_and_same_name(client, headers, app_config):
    barrier = Barrier(2)
    def upload():
        with closing(connect_db(app_config.db_path)) as db:
            barrier.wait(timeout=5)
            try:
                return ingest_document(db, filename="note.txt", raw_bytes=b"old").id
            except DuplicateDocumentError:
                return 0
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: upload(), range(2))) == [0, 1]
    def send(content):
        return client.post("/api/documents", headers=headers,
                           data={"file": (io.BytesIO(content), "note.txt")})
    conflict = send(b"old")
    assert conflict.status_code == 409 and "note (#1)" in conflict.json["error"]
    assert send(b"new").status_code == 201
    assert client.get("/api/documents").json["total"] == 2


def test_purge_only_linked_excerpts(client, headers, app_config):
    with closing(connect_db(app_config.db_path)) as db:
        for word in ("one", "two"):
            ingest_document(db, filename="note.txt", raw_bytes=f"orchard {word}".encode())
    result = client.post("/api/search", headers=headers, json={"question": "orchard"}).json
    cid = result["conversation"]["id"]
    payload = dict(question="orchard", conversation_id=cid, chunk_ids=[s["chunk_id"] for s in result["sources"]])
    pid = client.post("/api/inference/preview", headers=headers, json=payload).json["preview"]["preview_id"]
    answer = client.post("/api/inference/confirm", headers=headers, json=dict(preview_id=pid, confirmed=True)).json
    url = "/api/documents/1"
    assert client.delete(url, headers=headers, json={"purge_excerpts": True}).status_code == 400
    purge = {"purge_excerpts": True, "confirmed": True}
    with closing(connect_db(app_config.db_path)) as db:
        db.execute("""CREATE TRIGGER interrupt_delete BEFORE DELETE ON documents
                      BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        assert client.delete(url, headers=headers, json=purge).status_code == 500
        assert db.execute("SELECT count(*) FROM message_sources WHERE document_id=1").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'orchard'").fetchone()[0] == 2
        db.execute("DROP TRIGGER interrupt_delete")
    assert client.delete(url, headers=headers, json=purge).status_code == 200
    messages = client.get(f"/api/conversations/{cid}").json["messages"]
    assert len(messages) == 3 and messages[-1]["content"] == answer["content"]
    assert [[s["document_id"] for s in m["sources"]] for m in messages] == [[], [2], [2]]


def test_contention_and_bad_inputs(client, headers, app_config, monkeypatch):
    def quick_connection(path):
        db = connect_db(path)
        db.execute("PRAGMA busy_timeout=5")
        return db
    monkeypatch.setattr("app.connect_db", quick_connection)
    with closing(connect_db(app_config.db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        response = client.post("/api/search", json={"question": "dock"}, headers=headers)
        assert response.status_code == 503 and response.headers["Retry-After"] == "1"
        db.rollback()
    for path in ("/api/documents/" + "1"*5000, "/api/documents/9223372036854775808", "/?conversation_id=999999999999999999999",
                 "/api/conversations?page=-1", "/api/documents?limit=9999"):
        assert client.get(path).status_code == 400
    for question in ("\ud800", "x\0x", {}, ["term"]):
        assert client.post("/api/search", headers=headers, json={"question": question}).status_code == 400
    assert client.post("/api/conversations", data="{", content_type="application/json", headers=headers).status_code == 400
    assert client.get("/api/conversations").json["total"] == 0
