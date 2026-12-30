"""Batch 8B hardening tests: follow-up scope privacy and v1->v2 migration robustness."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from app import create_app, maintenance
from app.auth import authenticate_user, create_or_reset_owner
from app.database import (
    SCHEMA_VERSION,
    DatabaseError,
    apply_reference_schema,
    connect_db,
    get_all_preferences,
    init_db,
)
from app.providers.base import InferenceRequest, InferenceResponse, ProviderStatus
from app.services.conversations import (
    add_message,
    create_conversation,
    get_conversation_scope,
    set_conversation_scope,
)
from app.services.documents import ingest_document
from app.services.folders import create_folder, list_folder_tree
from app.services.grounding import scope_fingerprint
from app.services.retrieval import retrieve_chunks
from tests.conftest import login_client


def _build_realistic_v1_db(path, *, keep_wal: bool = False):
    """Build a synthetic schema v1 DB mirroring e154219 (owner, dupes, citations, prefs, FTS)."""
    conn = connect_db(path)
    conn.execute("BEGIN IMMEDIATE")
    apply_reference_schema(conn, version=1)
    conn.execute(
        "INSERT INTO schema_migrations(version, applied_at) VALUES (1, '2026-01-01T00:00:00+00:00')"
    )
    conn.execute("COMMIT")
    create_or_reset_owner(conn, "v1owner", "LegacyPass!12345")
    conn.execute(
        "INSERT INTO preferences(key, value, updated_at) VALUES ('theme', 'dark', '2026-01-01T00:00:00+00:00')"
    )
    # Ingest two documents including a legacy duplicate copy (identical sha256)
    conn.execute(
        """
        INSERT INTO documents(title, original_name, file_ext, byte_size, sha256, content, chunk_count, created_at)
        VALUES ('Atlas Old', 'atlas.txt', '.txt', 31, 'dup-sha-1', 'Atlas warehouse is Indigo bay.', 1, '2026-01-01T00:00:00+00:00')
        """
    )
    doc1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO document_chunks(document_id, chunk_index, start_char, end_char, content) "
        "VALUES (?, 0, 0, 31, 'Atlas warehouse is Indigo bay.')",
        (doc1,),
    )
    c1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute("INSERT INTO chunks_fts(rowid, content) VALUES (?, 'Atlas warehouse is Indigo bay.')", (c1,))

    conn.execute(
        """
        INSERT INTO documents(title, original_name, file_ext, byte_size, sha256, content, chunk_count, created_at)
        VALUES ('Atlas Copy', 'atlas_copy.txt', '.txt', 31, 'dup-sha-1', 'Atlas warehouse is Indigo bay.', 1, '2026-01-01T00:00:00+00:00')
        """
    )
    doc2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO document_chunks(document_id, chunk_index, start_char, end_char, content) "
        "VALUES (?, 0, 0, 31, 'Atlas warehouse is Indigo bay.')",
        (doc2,),
    )
    c2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute("INSERT INTO chunks_fts(rowid, content) VALUES (?, 'Atlas warehouse is Indigo bay.')", (c2,))

    conv_id = conn.execute(
        "INSERT INTO conversations(user_id, title, created_at, updated_at) "
        "VALUES (1, 'Legacy Thread', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
    ).lastrowid
    conn.execute(
        "INSERT INTO messages(conversation_id, role, mode, content, created_at) "
        "VALUES (?, 'user', 'question', 'Where is Atlas warehouse?', '2026-01-01T00:00:00+00:00')",
        (conv_id,),
    )
    ans_id = conn.execute(
        "INSERT INTO messages(conversation_id, role, mode, content, created_at) "
        "VALUES (?, 'assistant', 'offline_search', 'Found Atlas excerpt.', '2026-01-01T00:00:00+00:00')",
        (conv_id,),
    ).lastrowid
    conn.execute(
        """
        INSERT INTO message_sources(message_id, document_id, chunk_id, source_label, document_title, chunk_index, excerpt, rank_score)
        VALUES (?, ?, ?, 'S1', 'Atlas Old', 0, 'Atlas warehouse is Indigo bay.', -2.5)
        """,
        (ans_id, doc1, c1),
    )
    if keep_wal:
        # Leave an active WAL write committed but uncheckpointed
        conn.execute(
            "INSERT INTO messages(conversation_id, role, mode, content, created_at) "
            "VALUES (?, 'user', 'question', 'WAL uncheckpointed question', '2026-01-02T00:00:00+00:00')",
            (conv_id,),
        )
    conn.close()
    return doc1, doc2, conv_id


def test_scope_fingerprint_canonicalization():
    assert scope_fingerprint("all") == "all"
    assert scope_fingerprint("all", [1, 2]) == "all"
    assert scope_fingerprint("selected", [3, 1, 2, 2]) == scope_fingerprint("selected", [1, 2, 3])
    assert scope_fingerprint("selected", [1, 2]) != scope_fingerprint("selected", [1, 3])
    assert scope_fingerprint("selected", []) != scope_fingerprint("all")
    assert scope_fingerprint("invalid", [1]) is None


def test_followup_scope_privacy_and_outbound_payload(client, app_config):
    sent_payloads = []

    class CapturingFakeProvider:
        def status(self):
            return ProviderStatus(
                name="capture_ext",
                display_name="Capture External",
                model="cap-1",
                is_external=True,
                configured=True,
                note="Test capture",
                max_output_tokens=512,
            )

        def generate(self, req: InferenceRequest) -> InferenceResponse:
            sent_payloads.append(req.context.prompt_text)
            return InferenceResponse(text="Confirmed Copper [S1].", provider="capture_ext", model="cap-1")

    client.application.extensions["provider_registry"]._providers["capture_ext"] = CapturingFakeProvider()
    csrf = login_client(client)
    headers = {"X-CSRF-Token": csrf}

    client.post(
        "/api/settings",
        headers=headers,
        json={"provider": "capture_ext", "external_inference_enabled": True},
    )

    with closing(connect_db(app_config.db_path)) as db:
        d1 = ingest_document(db, filename="d1.txt", raw_bytes=b"Helios depot is Copper.")
        d2 = ingest_document(db, filename="d2.txt", raw_bytes=b"Orion depot is Cobalt.")

    conv_id = client.post("/api/conversations", headers=headers, json={"title": "Followup"}).json["conversation"]["id"]
    assert client.put(
        f"/api/conversations/{conv_id}/scope",
        headers=headers,
        json={"scope_mode": "selected", "document_ids": [d1.id]},
    ).status_code == 200

    # Turn 1 under restricted scope [d1]
    s1 = client.post(
        "/api/search",
        headers=headers,
        json={"question": "SECRET_TURN1_HELIOS depot", "conversation_id": conv_id, "scope_mode": "selected", "document_ids": [d1.id]},
    )
    assert s1.status_code == 200
    assert s1.json["scope_hash"].startswith("sel:")

    # Turn 2 under IDENTICAL restricted scope [d1] with follow_up=True -> ALLOWED
    s2 = client.post(
        "/api/search",
        headers=headers,
        json={
            "question": "Which depot?",
            "conversation_id": conv_id,
            "scope_mode": "selected",
            "document_ids": [d1.id],
            "follow_up": True,
        },
    )
    assert s2.status_code == 200
    assert s2.json["previous_id"] is not None

    # Preview & confirm includes previous question only when scope matches
    prev = client.post(
        "/api/inference/preview",
        headers=headers,
        json={
            "question": "Which depot?",
            "conversation_id": conv_id,
            "provider": "capture_ext",
            "chunk_ids": [s2.json["sources"][0]["chunk_id"]],
            "previous_id": s2.json["previous_id"],
            "scope_mode": "selected",
            "document_ids": [d1.id],
        },
    )
    assert prev.status_code == 200
    assert "SECRET_TURN1_HELIOS" in prev.json["preview"]["previous"]

    # Preview with DIFFERENT scope MUST fail closed (409)
    bad_prev = client.post(
        "/api/inference/preview",
        headers=headers,
        json={
            "question": "Which depot?",
            "conversation_id": conv_id,
            "provider": "capture_ext",
            "chunk_ids": [s2.json["sources"][0]["chunk_id"]],
            "previous_id": s2.json["previous_id"],
            "scope_mode": "all",
        },
    )
    assert bad_prev.status_code == 409

    # Confirm valid preview transmits exact expected prompt
    conf = client.post(
        "/api/inference/confirm",
        headers=headers,
        json={"preview_id": prev.json["preview"]["preview_id"], "provider": "capture_ext", "confirmed": True},
    )
    assert conf.status_code == 200
    assert "SECRET_TURN1_HELIOS" in sent_payloads[0]

    # Switching to DIFFERENT restricted scope [d2] with follow_up=True -> REJECTED (409)
    s_diff = client.post(
        "/api/search",
        headers=headers,
        json={
            "question": "What about Orion?",
            "conversation_id": conv_id,
            "scope_mode": "selected",
            "document_ids": [d2.id],
            "follow_up": True,
        },
    )
    assert s_diff.status_code == 409

    # Switching from restricted [d1] to unrestricted 'all' with follow_up=True -> REJECTED (409)
    s_all = client.post(
        "/api/search",
        headers=headers,
        json={
            "question": "What about all?",
            "conversation_id": conv_id,
            "scope_mode": "all",
            "follow_up": True,
        },
    )
    assert s_all.status_code == 409

    # Historical question with NULL scope_hash MUST fail closed (409)
    with closing(connect_db(app_config.db_path)) as db:
        add_message(
            db,
            user_id=1,
            conversation_id=conv_id,
            role="user",
            mode="question",
            content="Legacy unknown scope question",
            scope_hash=None,
        )
    s_legacy = client.post(
        "/api/search",
        headers=headers,
        json={
            "question": "Follow up on legacy?",
            "conversation_id": conv_id,
            "scope_mode": "all",
            "follow_up": True,
        },
    )
    assert s_legacy.status_code == 409

    # Separate conversation cannot access conv_id's previous question
    conv2 = client.post("/api/conversations", headers=headers, json={"title": "Other"}).json["conversation"]["id"]
    s_other = client.post(
        "/api/search",
        headers=headers,
        json={"question": "Follow up?", "conversation_id": conv2, "follow_up": True},
    )
    assert s_other.status_code == 400


def test_v1_wal_migration_repeated_startup_and_data_preservation(tmp_path):
    db_path = tmp_path / "wal_v1.sqlite3"
    doc1, doc2, conv_id = _build_realistic_v1_db(db_path, keep_wal=True)

    # First startup migrates v1 -> v2 including uncheckpointed WAL row
    init_db(db_path)
    # Repeated startup must be idempotent
    init_db(db_path)
    assert maintenance.verify_file(db_path) == SCHEMA_VERSION

    with closing(connect_db(db_path)) as db:
        assert authenticate_user(db, "v1owner", "LegacyPass!12345") == 1
        assert get_all_preferences(db)["theme"] == "dark"
        # Both duplicate docs preserved
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2
        # Uncheckpointed WAL message survived migration
        wal_msg = db.execute(
            "SELECT content, scope_hash FROM messages WHERE content='WAL uncheckpointed question'"
        ).fetchone()
        assert wal_msg is not None
        assert wal_msg["scope_hash"] is None  # historical -> fail closed
        # Citations preserved
        src = db.execute("SELECT document_id, source_label, excerpt FROM message_sources").fetchone()
        assert src["document_id"] == doc1
        assert src["source_label"] == "S1"
        assert "Indigo bay" in src["excerpt"]
        # FTS index still returns match
        hits = retrieve_chunks(db, "Atlas Indigo")
        assert len(hits) == 1
        # Conversation defaults to unrestricted 'all'
        scope = get_conversation_scope(db, 1, conv_id)
        assert scope["scope_mode"] == "all"


def test_malformed_and_future_schema_never_overwritten(tmp_path):
    db_path = tmp_path / "future.sqlite3"
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (99, '2026-01-01T00:00:00+00:00')")
        db.commit()

    with pytest.raises(DatabaseError, match="newer"):
        init_db(db_path)

    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 99

    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"definitely not a sqlite file")
    with pytest.raises((DatabaseError, sqlite3.DatabaseError)):
        init_db(corrupt)
    assert corrupt.read_bytes() == b"definitely not a sqlite file"


def test_v1_backup_restore_invalidates_sessions_and_preserves_auth(tmp_path):
    legacy = tmp_path / "legacy_src.sqlite3"
    _build_realistic_v1_db(legacy, keep_wal=False)
    snap = tmp_path / "v1_snap.sqlite3"
    with closing(sqlite3.connect(legacy)) as src, closing(sqlite3.connect(snap)) as dst:
        src.backup(dst)
        dst.execute("DELETE FROM sessions")
        dst.execute("CREATE TABLE snapshot_info(schema_version INTEGER, app_version TEXT, created TEXT)")
        dst.execute("INSERT INTO snapshot_info VALUES (1, '0.1.0', '20260101T000000Z')")
        dst.commit()

    target = tmp_path / "target.sqlite3"
    init_db(target)
    with closing(connect_db(target)) as db:
        create_or_reset_owner(db, "oldowner", "OldPass!12345")
        db.execute(
            "INSERT INTO sessions(token_hash, user_id, csrf_token, created_at, expires_at) "
            "VALUES ('tok', 1, 'csrf', '2026-01-01', '2099-01-01')"
        )

    recovery = maintenance.restore(snap, target, replace=True)
    assert recovery is not None and recovery.is_file()
    assert maintenance.verify_file(target) == 2

    with closing(connect_db(target)) as db:
        # Sessions invalidated
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        # Backed-up owner auth works
        assert authenticate_user(db, "v1owner", "LegacyPass!12345") == 1
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2
        assert retrieve_chunks(db, "Indigo")[0].excerpt == "Atlas warehouse is Indigo bay."


def test_cross_tab_stale_inference_scope_rejected_before_dispatch(client, app_config):
    calls = []

    class FakeProvider:
        def status(self):
            return ProviderStatus(
                name="tab_ext",
                display_name="Tab External",
                model="tab-1",
                is_external=True,
                configured=True,
                note="Test",
                max_output_tokens=512,
            )

        def generate(self, req: InferenceRequest) -> InferenceResponse:
            calls.append(req.context.prompt_text)
            return InferenceResponse(text="Answer [S1].", provider="tab_ext", model="tab-1")

    client.application.extensions["provider_registry"]._providers["tab_ext"] = FakeProvider()
    csrf = login_client(client)
    headers = {"X-CSRF-Token": csrf}

    client.post(
        "/api/settings",
        headers=headers,
        json={"provider": "tab_ext", "external_inference_enabled": True},
    )

    with closing(connect_db(app_config.db_path)) as db:
        d_inc = [ingest_document(db, filename=f"inc_{i}.txt", raw_bytes=f"Beacon fact {i} Copper".encode()).id for i in range(12)]
        d_other = ingest_document(db, filename="other.txt", raw_bytes=b"Beacon fact 20 Obsidian").id

    conv_id = client.post("/api/conversations", headers=headers, json={"title": "CrossTab"}).json["conversation"]["id"]
    assert client.put(
        f"/api/conversations/{conv_id}/scope",
        headers=headers,
        json={"scope_mode": "selected", "document_ids": d_inc},
    ).status_code == 200

    # Tab A searches and opens preview under [d_inc]
    s = client.post(
        "/api/search",
        headers=headers,
        json={"question": "Beacon Copper", "conversation_id": conv_id, "scope_mode": "selected", "document_ids": d_inc},
    )
    assert s.status_code == 200
    chunk_id = s.json["sources"][0]["chunk_id"]
    prev = client.post(
        "/api/inference/preview",
        headers=headers,
        json={
            "question": "Beacon Copper",
            "conversation_id": conv_id,
            "provider": "tab_ext",
            "chunk_ids": [chunk_id],
            "scope_mode": "selected",
            "document_ids": d_inc,
        },
    )
    assert prev.status_code == 200
    preview_id = prev.json["preview"]["preview_id"]

    # Tab B changes persisted scope of the same conversation to [d_other]
    assert client.put(
        f"/api/conversations/{conv_id}/scope",
        headers=headers,
        json={"scope_mode": "selected", "document_ids": [d_other]},
    ).status_code == 200

    # Tab A tries to preview again with outdated explicit IDs -> 409
    stale_prev = client.post(
        "/api/inference/preview",
        headers=headers,
        json={
            "question": "Beacon Copper",
            "conversation_id": conv_id,
            "provider": "tab_ext",
            "chunk_ids": [chunk_id],
            "scope_mode": "selected",
            "document_ids": d_inc,
        },
    )
    assert stale_prev.status_code == 409
    assert "scope changed" in stale_prev.json["error"].lower()

    # Tab A tries to confirm the earlier preview -> 409 and ZERO provider calls
    conf = client.post(
        "/api/inference/confirm",
        headers=headers,
        json={"preview_id": preview_id, "provider": "tab_ext", "confirmed": True},
    )
    assert conf.status_code == 409
    assert "scope changed" in conf.json["error"].lower()
    assert calls == []


def test_followup_reload_hashes_and_deleted_document_state(client, app_config):
    csrf = login_client(client)
    headers = {"X-CSRF-Token": csrf}

    with closing(connect_db(app_config.db_path)) as db:
        d1 = ingest_document(db, filename="one.txt", raw_bytes=b"Harbor crane Alpha").id
        d2 = ingest_document(db, filename="two.txt", raw_bytes=b"Harbor crane Beta").id

    conv_id = client.post("/api/conversations", headers=headers, json={"title": "ReloadCheck"}).json["conversation"]["id"]
    assert client.put(
        f"/api/conversations/{conv_id}/scope",
        headers=headers,
        json={"scope_mode": "selected", "document_ids": [d1, d2]},
    ).status_code == 200
    assert client.post(
        "/api/search",
        headers=headers,
        json={"question": "Harbor crane", "conversation_id": conv_id, "scope_mode": "selected", "document_ids": [d1, d2]},
    ).status_code == 200

    # Matching scope -> data-last-q-scope-hash equals data-current-scope-hash
    html_same = client.get(f"/?conversation_id={conv_id}").text
    expected_hash = scope_fingerprint("selected", [d1, d2])
    assert f'data-last-q-scope-hash="{expected_hash}"' in html_same
    assert f'data-current-scope-hash="{expected_hash}"' in html_same

    # Change scope to [d1] only -> reload shows differing hashes
    assert client.put(
        f"/api/conversations/{conv_id}/scope",
        headers=headers,
        json={"scope_mode": "selected", "document_ids": [d1]},
    ).status_code == 200
    html_changed = client.get(f"/?conversation_id={conv_id}").text
    new_hash = scope_fingerprint("selected", [d1])
    assert f'data-last-q-scope-hash="{expected_hash}"' in html_changed
    assert f'data-current-scope-hash="{new_hash}"' in html_changed

    # Partial deletion: select [d1, d2], delete d2 -> 1 of 1 documents (1 missing), still searchable
    assert client.put(
        f"/api/conversations/{conv_id}/scope",
        headers=headers,
        json={"scope_mode": "selected", "document_ids": [d1, d2]},
    ).status_code == 200
    assert client.delete(f"/api/documents/{d2}", headers=headers).status_code == 200
    html_partial = client.get(f"/?conversation_id={conv_id}").text
    assert "1 of 1 documents (1 missing)" in html_partial
    assert f'data-scope-ids="[{d1}]"' in html_partial
    assert 'data-missing-count="1"' in html_partial
    s_partial = client.post("/api/search", headers=headers, json={"question": "Harbor crane", "conversation_id": conv_id})
    assert s_partial.status_code == 200
    assert s_partial.json["sources"][0]["document_id"] == d1

    # Complete deletion: delete d1 -> 0 documents selected (2 missing), is-empty, restricted mode preserved
    assert client.delete(f"/api/documents/{d1}", headers=headers).status_code == 200
    html_empty = client.get(f"/?conversation_id={conv_id}").text
    assert "0 documents selected (2 missing)" in html_empty
    assert "is-empty" in html_empty
    assert 'data-scope-ids="[]"' in html_empty
    assert 'data-missing-count="2"' in html_empty
    assert 'data-scope-mode="selected"' in html_empty
