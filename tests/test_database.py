"""Database initialization, persistence, integrity, and transaction tests."""

from __future__ import annotations

import sqlite3

import pytest

from app.auth import create_or_reset_owner
from app.database import SCHEMA_VERSION, connect_db, init_db, verify_fts5_available
from app.services.conversations import add_message, create_conversation, get_conversation, get_messages
from app.services.documents import ingest_document


def test_schema_init_idempotent_and_fts5_available(app_config):
    init_db(app_config.db_path)
    init_db(app_config.db_path)  # idempotent second call
    conn = connect_db(app_config.db_path)
    try:
        verify_fts5_available(conn)
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        assert int(row["v"]) == SCHEMA_VERSION
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk == 1
    finally:
        conn.close()


def test_single_user_check_constraint_and_foreign_keys(app_config):
    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    try:
        create_or_reset_owner(conn, "owner", "ValidPass!12345")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO users(id, username, password_hash, created_at, updated_at) "
                "VALUES (2, 'other', 'x', 'now', 'now')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO conversations(user_id, title, created_at, updated_at) "
                "VALUES (999, 'orphan', 'now', 'now')"
            )
    finally:
        conn.close()


def test_conversation_persistence_and_isolation(app_config):
    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    try:
        create_or_reset_owner(conn, "owner", "ValidPass!12345")
        c1 = create_conversation(conn, 1, "Alpha chat")
        c2 = create_conversation(conn, 1, "Beta chat")
        add_message(conn, user_id=1, conversation_id=c1.id, role="user", mode="question", content="Alpha q")
        add_message(conn, user_id=1, conversation_id=c2.id, role="user", mode="question", content="Beta q")
    finally:
        conn.close()

    # Reopen connection (simulates restart)
    conn2 = connect_db(app_config.db_path)
    try:
        m1 = get_messages(conn2, 1, c1.id)
        m2 = get_messages(conn2, 1, c2.id)
        assert [m.content for m in m1] == ["Alpha q"]
        assert [m.content for m in m2] == ["Beta q"]
        # Wrong user cannot access
        assert get_conversation(conn2, 999, c1.id) is None
        assert get_messages(conn2, 999, c1.id) == []
    finally:
        conn2.close()


def test_document_ingest_transaction_rollback_on_failure(app_config, monkeypatch):
    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    try:
        # Force chunking failure mid-way or invalid document leaves 0 rows.
        before = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        assert before == 0
        with pytest.raises(ValueError):
            ingest_document(conn, filename="bad.pdf", raw_bytes=b"%PDF-1.4")
        after = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        assert after == 0
    finally:
        conn.close()
