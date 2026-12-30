"""Tests for Batch 8: schema v2 migration, virtual folders, and multi-document retrieval isolation."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from app import create_app, maintenance
from app.database import (
    SCHEMA_VERSION,
    DatabaseError,
    apply_reference_schema,
    connect_db,
    init_db,
    migrate_v1_to_v2,
)
from app.providers.base import InferenceRequest, InferenceResponse, ProviderStatus
from app.services.conversations import (
    add_message,
    create_conversation,
    get_conversation_scope,
    set_conversation_scope,
)
from app.services.documents import delete_document, ingest_document
from app.services.folders import (
    MAX_FOLDER_DEPTH,
    FolderConflictError,
    FolderNotFoundError,
    FolderValidationError,
    create_folder,
    delete_folder,
    get_descendant_folder_ids,
    get_folder_document_ids,
    list_folder_tree,
    move_documents,
    move_folder,
    rename_folder,
)
from app.services.retrieval import retrieve_chunks
from tests.conftest import login_client


def _create_v1_database(path):
    """Create a realistic schema v1 database with documents, chunks, FTS, and conversation."""
    conn = connect_db(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        apply_reference_schema(conn, version=1)
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (1, '2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO users(id, username, password_hash, created_at, updated_at) "
            "VALUES (1, 'owner', 'hash', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        doc_cur = conn.execute(
            """
            INSERT INTO documents(title, original_name, file_ext, byte_size, sha256, content, chunk_count, created_at)
            VALUES ('Legacy Doc', 'legacy.txt', '.txt', 24, 'abc123', 'Legacy beacon alpha fact', 1, '2026-01-01T00:00:00+00:00')
            """
        )
        doc_id = doc_cur.lastrowid
        chunk_cur = conn.execute(
            "INSERT INTO document_chunks(document_id, chunk_index, start_char, end_char, content) "
            "VALUES (?, 0, 0, 24, 'Legacy beacon alpha fact')",
            (doc_id,),
        )
        chunk_id = chunk_cur.lastrowid
        conn.execute("INSERT INTO chunks_fts(rowid, content) VALUES (?, 'Legacy beacon alpha fact')", (chunk_id,))
        conv_cur = conn.execute(
            "INSERT INTO conversations(user_id, title, created_at, updated_at) "
            "VALUES (1, 'Legacy Chat', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        conv_id = conv_cur.lastrowid
        msg_cur = conn.execute(
            "INSERT INTO messages(conversation_id, role, mode, content, created_at) "
            "VALUES (?, 'assistant', 'offline_search', 'Found excerpt', '2026-01-01T00:00:00+00:00')",
            (conv_id,),
        )
        conn.execute(
            """
            INSERT INTO message_sources(message_id, document_id, chunk_id, source_label, document_title, chunk_index, excerpt, rank_score)
            VALUES (?, ?, ?, 'S1', 'Legacy Doc', 0, 'Legacy beacon alpha fact', -1.0)
            """,
            (msg_cur.lastrowid, doc_id, chunk_id),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()


def test_fresh_v2_schema_and_validation(tmp_path):
    db_path = tmp_path / "fresh.sqlite3"
    init_db(db_path)
    assert maintenance.verify_file(db_path) == SCHEMA_VERSION
    with closing(connect_db(db_path)) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 2
        cols = {r[1] for r in db.execute("PRAGMA table_info(documents)")}
        assert "folder_id" in cols
        conv_cols = {r[1] for r in db.execute("PRAGMA table_info(conversations)")}
        assert {"scope_mode", "scope_document_ids"}.issubset(conv_cols)


def test_v1_to_v2_migration_preserves_data(tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    _create_v1_database(db_path)

    init_db(db_path)
    assert maintenance.verify_file(db_path) == 2

    with closing(connect_db(db_path)) as db:
        doc = db.execute("SELECT id, sha256, folder_id, content FROM documents").fetchone()
        assert doc["id"] == 1
        assert doc["sha256"] == "abc123"
        assert doc["folder_id"] is None
        conv = db.execute("SELECT id, scope_mode, scope_document_ids FROM conversations").fetchone()
        assert conv["scope_mode"] == "all"
        assert conv["scope_document_ids"] is None
        src = db.execute("SELECT source_label, excerpt FROM message_sources").fetchone()
        assert src["source_label"] == "S1"
        assert src["excerpt"] == "Legacy beacon alpha fact"
        hits = retrieve_chunks(db, "beacon alpha")
        assert len(hits) == 1 and hits[0].document_id == 1


def test_migration_rollback_on_injected_failure(tmp_path, monkeypatch):
    db_path = tmp_path / "rollback.sqlite3"
    _create_v1_database(db_path)

    import app.database as db_mod

    def broken_migrate(_conn):
        _conn.execute("CREATE TABLE folders (id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("injected migration failure")

    monkeypatch.setattr(db_mod, "migrate_v1_to_v2", broken_migrate)

    with pytest.raises(DatabaseError, match="injected migration failure"):
        init_db(db_path)

    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "folders" not in tables
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1


def test_legacy_v1_backup_restore_migrates_to_v2(tmp_path):
    legacy = tmp_path / "legacy_live.sqlite3"
    _create_v1_database(legacy)
    snap = tmp_path / "legacy_v1_backup.sqlite3"
    with closing(sqlite3.connect(legacy)) as src, closing(sqlite3.connect(snap)) as dst:
        src.backup(dst)
        dst.execute("DELETE FROM sessions")
        dst.execute("CREATE TABLE snapshot_info(schema_version INTEGER, app_version TEXT, created TEXT)")
        dst.execute("INSERT INTO snapshot_info VALUES (1, '0.1.0', '20260101T000000Z')")
        dst.commit()

    target = tmp_path / "restored.sqlite3"
    assert maintenance.restore(snap, target) is None
    assert maintenance.verify_file(target) == 2

    with closing(connect_db(target)) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 2
        assert retrieve_chunks(db, "beacon")[0].document_title == "Legacy Doc"


def test_folder_crud_nesting_cycles_and_deletion(tmp_path):
    db_path = tmp_path / "folders.sqlite3"
    init_db(db_path)
    with closing(connect_db(db_path)) as db:
        root_a = create_folder(db, "Research")
        sub_b = create_folder(db, "Marine", parent_id=root_a.id)
        sub_c = create_folder(db, "Acoustic", parent_id=sub_b.id)

        # Validation checks
        for bad in ("", "   ", "a/b", "a\\b", "..", ".", "bad\x00name", "x" * 81):
            with pytest.raises(FolderValidationError):
                create_folder(db, bad)

        # Duplicate sibling (case-insensitive)
        with pytest.raises(FolderConflictError):
            create_folder(db, "research")

        # Self-parenting & cycle prevention
        with pytest.raises(FolderValidationError, match="itself"):
            move_folder(db, root_a.id, root_a.id)
        with pytest.raises(FolderValidationError, match="subfolder"):
            move_folder(db, root_a.id, sub_c.id)

        # Rename
        renamed = rename_folder(db, sub_b.id, "Oceanography")
        assert renamed.name == "Oceanography"

        # Ingest docs and verify recursive listing without N+1 content loads
        d1 = ingest_document(db, filename="d1.txt", raw_bytes=b"alpha fact", folder_id=root_a.id)
        d2 = ingest_document(db, filename="d2.txt", raw_bytes=b"beta fact", folder_id=sub_b.id)
        d3 = ingest_document(db, filename="d3.txt", raw_bytes=b"gamma fact", folder_id=sub_c.id)
        d4 = ingest_document(db, filename="d4.txt", raw_bytes=b"root fact")

        assert set(get_descendant_folder_ids(db, root_a.id)) == {root_a.id, sub_b.id, sub_c.id}
        assert get_folder_document_ids(db, root_a.id, recursive=True) == [d1.id, d2.id, d3.id]
        assert get_folder_document_ids(db, root_a.id, recursive=False) == [d1.id]

        tree = list_folder_tree(db)
        assert tree["total_documents"] == 4
        assert tree["unfiled_count"] == 1
        by_id = {f["id"]: f for f in tree["folders"]}
        assert by_id[root_a.id]["total_document_count"] == 3
        assert by_id[root_a.id]["direct_document_count"] == 1
        assert by_id[root_a.id]["child_folder_count"] == 1

        # Move document without re-indexing
        before_chunks = db.execute("SELECT id, content FROM document_chunks WHERE document_id=?", (d3.id,)).fetchall()
        before_hash = db.execute("SELECT sha256 FROM documents WHERE id=?", (d3.id,)).fetchone()[0]
        assert move_documents(db, [d3.id], root_a.id) == 1
        after_chunks = db.execute("SELECT id, content FROM document_chunks WHERE document_id=?", (d3.id,)).fetchall()
        after_hash = db.execute("SELECT sha256 FROM documents WHERE id=?", (d3.id,)).fetchone()[0]
        assert [dict(r) for r in before_chunks] == [dict(r) for r in after_chunks]
        assert before_hash == after_hash

        # Bulk move
        assert move_documents(db, [d1.id, d2.id], None) == 2
        assert list_folder_tree(db)["unfiled_count"] == 3

        # Delete folder preserves contained docs and child folders (moves to parent)
        res = delete_folder(db, root_a.id)
        assert res["moved_documents"] == 1  # d3
        assert res["moved_folders"] == 1  # sub_b
        assert db.execute("SELECT folder_id FROM documents WHERE id=?", (d3.id,)).fetchone()[0] is None
        assert db.execute("SELECT parent_id FROM folders WHERE id=?", (sub_b.id,)).fetchone()[0] is None
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 4


def test_folder_max_depth_limit(tmp_path):
    db_path = tmp_path / "depth.sqlite3"
    init_db(db_path)
    with closing(connect_db(db_path)) as db:
        parent = None
        for i in range(MAX_FOLDER_DEPTH):
            parent = create_folder(db, f"level_{i}", parent_id=parent.id if parent else None)
        with pytest.raises(FolderValidationError, match="depth"):
            create_folder(db, "too_deep", parent_id=parent.id)


def test_select_12_of_20_and_conflict_isolation(tmp_path):
    """Select 12 of 20 docs; excluded 8 have stronger keyword matches and conflicting facts."""
    db_path = tmp_path / "isolation.sqlite3"
    init_db(db_path)
    with closing(connect_db(db_path)) as db:
        f_inc = create_folder(db, "Included")
        f_inc_sub = create_folder(db, "IncludedSub", parent_id=f_inc.id)
        f_exc = create_folder(db, "Excluded")

        included_ids = []
        for i in range(12):
            folder = f_inc.id if i < 6 else f_inc_sub.id
            doc = ingest_document(
                db,
                filename=f"inc_{i:02d}.txt",
                raw_bytes=f"Project Helios warehouse is Copper. Record {i}.".encode(),
                folder_id=folder,
            )
            included_ids.append(doc.id)

        excluded_ids = []
        for i in range(8):
            # Repeat keywords heavily so excluded docs rank #1 if scope leaks.
            text = (
                f"Project Helios warehouse Project Helios warehouse Project Helios warehouse "
                f"is SECRET_EXCLUDED_OBSIDIAN. Record {i}."
            )
            doc = ingest_document(db, filename=f"exc_{i:02d}.txt", raw_bytes=text.encode(), folder_id=f_exc.id)
            excluded_ids.append(doc.id)

        # Unrestricted search finds the stronger excluded doc
        all_hits = retrieve_chunks(db, "Project Helios warehouse", top_k=4)
        assert any("SECRET_EXCLUDED_OBSIDIAN" in h.excerpt for h in all_hits)

        # Restricted to 12 included docs: NEVER returns excluded docs
        scoped_hits = retrieve_chunks(db, "Project Helios warehouse", top_k=4, document_ids=included_ids)
        assert len(scoped_hits) == 4
        for hit in scoped_hits:
            assert hit.document_id in set(included_ids)
            assert "SECRET_EXCLUDED_OBSIDIAN" not in hit.excerpt
            assert "Copper" in hit.excerpt

        # Empty selection returns [] immediately (never broadens)
        assert retrieve_chunks(db, "Project Helios warehouse", top_k=4, document_ids=[]) == []


def test_temp_table_scope_over_500_documents(tmp_path):
    db_path = tmp_path / "large_scope.sqlite3"
    init_db(db_path)
    with closing(connect_db(db_path)) as db:
        ids = []
        for i in range(520):
            d = ingest_document(db, filename=f"d{i}.txt", raw_bytes=f"sentinel term item{i}".encode())
            ids.append(d.id)
        excluded = ingest_document(
            db,
            filename="excluded.txt",
            raw_bytes=b"sentinel term sentinel term sentinel term EXCLUDED_MARKER",
        )
        hits = retrieve_chunks(db, "sentinel term", top_k=4, document_ids=ids)
        assert hits
        assert all(h.document_id != excluded.id for h in hits)
        assert all("EXCLUDED_MARKER" not in h.excerpt for h in hits)


def test_api_folders_scope_persistence_and_external_isolation(client, app_config):
    # Register a fake external provider to inspect transmitted payloads
    sent_payloads = []

    class FakeExternalProvider:
        def status(self):
            return ProviderStatus(
                name="fake_ext",
                display_name="Fake External",
                model="fake-1",
                is_external=True,
                configured=True,
                note="Test fake",
                max_output_tokens=512,
            )

        def generate(self, req: InferenceRequest) -> InferenceResponse:
            sent_payloads.append(req.context.prompt_text)
            return InferenceResponse(text="Warehouse Copper [S1].", provider="fake_ext", model="fake-1")

    client.application.extensions["provider_registry"]._providers["fake_ext"] = FakeExternalProvider()

    # Unauthenticated access rejected
    assert client.get("/api/folders").status_code == 401
    assert client.post("/api/folders", json={"name": "Nope"}).status_code == 401

    csrf = login_client(client)
    headers = {"X-CSRF-Token": csrf}

    # CSRF required on mutating endpoints
    assert client.post("/api/folders", json={"name": "NoCsrf"}).status_code == 403

    # Configure fake external provider
    r = client.post(
        "/api/settings",
        headers=headers,
        json={"provider": "fake_ext", "external_inference_enabled": True},
    )
    assert r.status_code == 200

    # Create folders
    f1 = client.post("/api/folders", headers=headers, json={"name": "Public"}).json["folder"]
    f2 = client.post("/api/folders", headers=headers, json={"name": "Private"}).json["folder"]

    with closing(connect_db(app_config.db_path)) as db:
        d_inc = ingest_document(db, filename="pub.txt", raw_bytes=b"Helios port is Copper.", folder_id=f1["id"])
        d_exc = ingest_document(
            db,
            filename="priv.txt",
            raw_bytes=b"Helios port Helios port Helios port SECRET_LEAK_TOKEN.",
            folder_id=f2["id"],
        )

    # Create conversation and persist restricted scope
    conv_id = client.post("/api/conversations", headers=headers, json={"title": "Scoped"}).json["conversation"]["id"]
    put_scope = client.put(
        f"/api/conversations/{conv_id}/scope",
        headers=headers,
        json={"scope_mode": "selected", "document_ids": [d_inc.id]},
    )
    assert put_scope.status_code == 200
    assert put_scope.json["scope_mode"] == "selected"
    assert put_scope.json["document_ids"] == [d_inc.id]

    # New document uploaded into f1 MUST NOT enter existing restricted snapshot
    with closing(connect_db(app_config.db_path)) as db:
        ingest_document(db, filename="new_after.txt", raw_bytes=b"Helios port NEW_AFTER_SNAPSHOT.", folder_id=f1["id"])

    # Search respects persisted restricted scope
    s = client.post("/api/search", headers=headers, json={"question": "Helios port", "conversation_id": conv_id})
    assert s.status_code == 200
    assert s.json["selected_document_count"] == 1
    assert s.json["contributing_document_count"] == 1
    assert len(s.json["sources"]) == 1
    assert "Copper" in s.json["sources"][0]["excerpt"]
    assert "SECRET_LEAK_TOKEN" not in s.json["sources"][0]["excerpt"]
    assert "NEW_AFTER_SNAPSHOT" not in s.json["sources"][0]["excerpt"]

    # Empty selection rejected explicitly
    empty_s = client.post(
        "/api/search",
        headers=headers,
        json={"question": "Helios port", "scope_mode": "selected", "document_ids": []},
    )
    assert empty_s.status_code == 400

    # Invalid / malformed IDs rejected
    assert client.post("/api/search", headers=headers, json={"question": "Helios", "document_ids": ["bad"]}).status_code == 400
    assert client.post("/api/search", headers=headers, json={"question": "Helios", "document_ids": [True]}).status_code == 400
    assert client.post("/api/search", headers=headers, json={"question": "Helios", "document_ids": [99999]}).status_code == 404

    # Preview rejects chunk from outside restricted scope
    with closing(connect_db(app_config.db_path)) as db:
        exc_chunk_id = db.execute("SELECT id FROM document_chunks WHERE document_id=?", (d_exc.id,)).fetchone()[0]
    bad_prev = client.post(
        "/api/inference/preview",
        headers=headers,
        json={
            "question": "Helios port",
            "conversation_id": conv_id,
            "provider": "fake_ext",
            "chunk_ids": [exc_chunk_id],
        },
    )
    assert bad_prev.status_code == 409

    # Valid preview reports selected vs contributing document counts
    inc_chunk_id = s.json["sources"][0]["chunk_id"]
    prev = client.post(
        "/api/inference/preview",
        headers=headers,
        json={
            "question": "Helios port",
            "conversation_id": conv_id,
            "provider": "fake_ext",
            "chunk_ids": [inc_chunk_id],
        },
    )
    assert prev.status_code == 200
    p = prev.json["preview"]
    assert p["selected_document_count"] == 1
    assert p["contributing_document_count"] == 1

    # Confirm transmits ONLY allowed excerpt to fake external provider
    conf = client.post(
        "/api/inference/confirm",
        headers=headers,
        json={"preview_id": p["preview_id"], "provider": "fake_ext", "confirmed": True},
    )
    assert conf.status_code == 200
    assert len(sent_payloads) == 1
    assert "Copper" in sent_payloads[0]
    assert "SECRET_LEAK_TOKEN" not in sent_payloads[0]

    # Deleting the scoped doc must NOT broaden the conversation to 'all'
    with closing(connect_db(app_config.db_path)) as db:
        delete_document(db, d_inc.id)
    scope_after = client.get(f"/api/conversations/{conv_id}/scope").json
    assert scope_after["scope_mode"] == "selected"
    assert scope_after["active_document_ids"] == []
    assert scope_after["missing_count"] == 1
    # Searching now fails cleanly instead of broadening
    assert client.post("/api/search", headers=headers, json={"question": "Helios", "conversation_id": conv_id}).status_code == 400


def test_backup_restore_preserves_folders_and_scopes(tmp_path):
    src = tmp_path / "source.sqlite3"
    init_db(src)
    with closing(connect_db(src)) as db:
        db.execute(
            "INSERT INTO users(id, username, password_hash, created_at, updated_at) "
            "VALUES (1, 'owner', 'hash', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        folder = create_folder(db, "Archive")
        sub = create_folder(db, "2026", parent_id=folder.id)
        d1 = ingest_document(db, filename="a.txt", raw_bytes=b"backup folder doc", folder_id=sub.id)
        conv = create_conversation(db, 1, "Scoped Backup Chat")
        set_conversation_scope(db, 1, conv.id, "selected", [d1.id])

    snap = maintenance.backup(src, tmp_path / "backup_v2.sqlite3")
    dest = tmp_path / "dest.sqlite3"
    maintenance.restore(snap, dest)

    with closing(connect_db(dest)) as db:
        tree = list_folder_tree(db)
        assert len(tree["folders"]) == 2
        assert tree["total_documents"] == 1
        assert tree["unfiled_count"] == 0
        scope = get_conversation_scope(db, 1, conv.id)
        assert scope["scope_mode"] == "selected"
        assert scope["document_ids"] == [d1.id]


def test_hosting_aware_ui_wording(client):
    login_html = client.get("/login").text
    assert "Local-only access" not in login_html
    assert "Lightweight local RAG assistant" not in login_html
    assert "Private owner access" in login_html
    assert "self-hosted RAG assistant" in login_html

    login_client(client)
    index_html = client.get("/").text
    assert "Search is local" not in index_html
    assert "Server-side SQLite search" in index_html
    assert "scope-toggle-btn" in index_html

    settings_html = client.get("/settings").text
    assert "Local SQLite" not in settings_html
    assert "Server-side SQLite" in settings_html
