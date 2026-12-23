"""Interleave independent SQLite writes at the retrieval/persistence boundary."""

from contextlib import closing

import pytest

from app import routes
from app.database import connect_db
from app.services.documents import delete_document, ingest_document
from tests.conftest import login_client


@pytest.mark.parametrize("change,status", [
    ("delete", 409), ("modify", 409), ("empty_scope", 409),
    ("conversation", 404), ("insert_failure", 500),
])
def test_search_rollback(client, app_config, monkeypatch, change, status):
    headers = {"X-CSRF-Token": login_client(client)}
    body = {"question": "juniper"}
    with closing(connect_db(app_config.db_path)) as other:
        doc = ingest_document(other, filename="a.txt", raw_bytes=b"juniper dock")
        if change == "empty_scope":
            body.update(question="absent", document_id=doc.id)
        if change == "conversation":
            created = client.post("/api/conversations", json={}, headers=headers)
            body["conversation_id"] = created.get_json()["conversation"]["id"]
        if change == "insert_failure":
            other.execute("""CREATE TRIGGER fail_source BEFORE INSERT ON message_sources
                             BEGIN SELECT RAISE(ABORT, 'injected'); END""")

        retrieve = routes.retrieve_chunks
        def interleave(conn, *args, **kwargs):
            hits = retrieve(conn, *args, **kwargs)
            assert bool(hits) == (change != "empty_scope")
            if change in ("delete", "empty_scope"):
                assert delete_document(other, doc.id)
            elif change == "modify":
                other.execute("UPDATE document_chunks SET content='changed'")
            elif change == "conversation":
                other.execute("DELETE FROM conversations WHERE id=?", (body["conversation_id"],))
            return hits

        monkeypatch.setattr(routes, "retrieve_chunks", interleave)
        client.application.config["PROPAGATE_EXCEPTIONS"] = False
        response = client.post("/api/search", json=body, headers=headers)
        counts = [other.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in ("conversations", "messages", "message_sources")]
        assert (response.status_code, counts) == (status, [0, 0, 0])
        assert response.is_json and response.get_json()["error"]
        assert not other.execute("PRAGMA foreign_key_check").fetchall()
        if change in ("delete", "empty_scope"):
            assert not other.execute("SELECT * FROM documents").fetchall()


@pytest.mark.parametrize("selection,status", [(-1, 400), (2**63, 400), (999, 404)])
def test_invalid_scope_creates_nothing(client, selection, status):
    headers = {"X-CSRF-Token": login_client(client)}
    response = client.post("/api/search", headers=headers,
                           json={"question": "dock", "document_id": selection})
    assert response.status_code == status
    assert client.get("/api/conversations").get_json()["conversations"] == []


def test_zero_hits_and_retained_history(client, app_config):
    for endpoint in ("/api/search", "/api/inference/preview", "/api/inference/confirm"):
        assert client.post(endpoint, json={}).status_code == 401
    headers = {"X-CSRF-Token": login_client(client)}
    for endpoint in ("/api/search", "/api/inference/preview", "/api/inference/confirm"):
        assert client.post(endpoint, json={}).status_code == 403

    with closing(connect_db(app_config.db_path)) as conn:
        doc = ingest_document(conn, filename="a.txt", raw_bytes=b"juniper dock")
    result = client.post("/api/search", headers=headers, json={"question": "dock"}).get_json()
    cid = result["conversation"]["id"]
    assert result["sources"][0]["document_id"] == doc.id
    assert client.delete(f"/api/documents/{doc.id}", headers=headers).status_code == 200
    body = {"conversation_id": cid, "question": "dock"}
    empty = client.post("/api/search", headers=headers, json=body).get_json()
    assert empty["sources"] == []
    preview = client.post("/api/inference/preview", headers=headers, json={**body, "chunk_ids": []})
    assert preview.status_code == 400
    messages = client.get(f"/api/conversations/{cid}").get_json()["messages"]
    assert [m["mode"] for m in messages] == ["question", "offline_search"] * 2
    source = messages[1]["sources"][0]
    assert source["document_id"] is None and source["chunk_id"] is None
    assert source["excerpt"] == "juniper dock"
    assert messages[-1]["sources"] == []
