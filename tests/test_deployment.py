import os
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from app import create_app, maintenance
from app.config import AppConfig
from app.database import connect_db, init_db
from app.services.documents import ingest_document
from app.services.retrieval import retrieve_chunks
from app.storage import storage_status
from tests.conftest import login_client


def test_live_snapshot_and_recovery(client, app_config, tmp_path):
    db = app_config.db_path
    dest = tmp_path / "export.sqlite3"
    headers = {"X-CSRF-Token": login_client(client)}
    with closing(connect_db(db)) as writer:
        ingest_document(writer, filename="seed.txt", raw_bytes=b"Ferry pier 47")
        post = client.post("/api/search", headers=headers, json={"question": "Ferry"})
        cid = post.json["conversation"]["id"]
        assert client.post("/api/settings", headers=headers, json={"theme": "dark"}).status_code == 200
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE preferences SET value='light' WHERE key='theme'")
        maintenance.backup(db, dest)
        writer.commit()
        assert client.get("/api/documents").status_code == 200
    with closing(sqlite3.connect(dest)) as snapshot:
        assert snapshot.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        assert snapshot.execute("SELECT value FROM preferences WHERE key='theme'").fetchone()[0] == "dark"
        assert snapshot.execute("SELECT schema_version FROM snapshot_info").fetchone()[0] == 2
    if os.name == "posix":
        assert dest.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        maintenance.backup(db, dest)
    with pytest.raises(ValueError, match="replace"):
        maintenance.restore(dest, db)
    with maintenance.exclusive(db.parent), pytest.raises(RuntimeError, match="Stop"):
        maintenance.restore(dest, db, replace=True)
    recovery = maintenance.restore(dest, db, replace=True)
    with closing(sqlite3.connect(recovery)) as old:
        assert old.execute("SELECT value FROM preferences WHERE key='theme'").fetchone()[0] == "light"
    assert client.get("/api/documents").status_code == 401
    login_client(client)
    assert len(client.get(f"/api/conversations/{cid}").json["messages"]) == 2
    with closing(connect_db(db)) as restored:
        assert retrieve_chunks(restored, "pier")[0].excerpt == "Ferry pier 47"
        assert restored.execute("SELECT value FROM preferences WHERE key='theme'").fetchone()[0] == "dark"


def test_reject_invalid_and_recover_after_publish(tmp_path, monkeypatch):
    target = tmp_path / "main.db"
    init_db(target)
    snap = maintenance.backup(target, tmp_path/"good.db")
    other = tmp_path/"other.db"
    assert maintenance.restore(snap, other) is None
    with closing(connect_db(target)) as db:
        ingest_document(db, filename="after.md", raw_bytes=b"Preserve this")
    corrupt = tmp_path/"broken.db"
    corrupt.write_bytes(b"not sqlite")
    with pytest.raises(sqlite3.Error):
        maintenance.restore(corrupt, target, replace=True)
    incompatible = maintenance.backup(other, tmp_path/"future.db")
    with closing(sqlite3.connect(incompatible)) as db:
        db.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (99, '2026-01-01T00:00:00+00:00')")
        db.commit()
    with pytest.raises(ValueError, match="schema"):
        maintenance.restore(incompatible, target, replace=True)

    def injected(path):
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
        raise OSError("injected verification failure")
    monkeypatch.setattr(maintenance, "verify_file", injected)
    with pytest.raises(OSError, match="injected"):
        maintenance.restore(snap, target, replace=True)
    with closing(connect_db(target)) as db:
        assert retrieve_chunks(db, "Preserve")[0].excerpt == "Preserve this"


def test_environment_and_volume_guard(tmp_path, monkeypatch):
    def config():
        return AppConfig.from_env(load_dotenv=False, testing=True)
    monkeypatch.setenv("AI_RAG_LITE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PORT", "9421")
    cfg = config()
    assert cfg.port == 9421 and cfg.host == "127.0.0.1" and not cfg.cookie_secure
    monkeypatch.setenv("AI_RAG_LITE_PORT", "8089")
    monkeypatch.setenv("AI_RAG_LITE_REQUIRE_DB", "1")
    monkeypatch.setenv("AI_RAG_LITE_COOKIE_SECURE", "true")
    monkeypatch.setenv("AI_RAG_LITE_STORAGE_MB", "500")
    cfg = config()
    assert cfg.port == 8089 and cfg.cookie_secure and cfg.storage_budget_mb == 500
    with pytest.raises(RuntimeError, match="missing"):
        create_app(cfg)
    assert not cfg.db_path.exists()
    init_db(cfg.db_path)
    with pytest.raises(RuntimeError, match="owner"):
        create_app(cfg)
    monkeypatch.setenv("AI_RAG_LITE_PORT", "65536")
    with pytest.raises(ValueError):
        config()


def test_storage_privacy_health_and_full(app_config, client, monkeypatch):
    cfg = replace(app_config, require_db=True, storage_budget_mb=1, storage_warn_percent=60)
    client = create_app(cfg).test_client()
    assert client.get("/health").json == {"status": "ok"}
    assert client.get("/health", headers={"Host": "outside.test", "X-Forwarded-Host": "localhost"}).status_code == 400
    assert client.get("/settings").status_code == 302
    token = login_client(client)
    (cfg.data_dir/"sample").write_bytes(b"x"*650000)
    with closing(connect_db(cfg.db_path)) as db:
        stats = storage_status(cfg, db)
        assert stats["warning"] and stats["total"] >= stats["database"] + 650000
    html = client.get("/settings").text
    assert "near capacity" in html and str(cfg.data_dir) not in html
    assert "0 documents · 0 conversations" in html
    assert client.post("/api/conversations", headers={"X-CSRF-Token": token}, json={}).status_code == 201
    with closing(connect_db(cfg.db_path)) as db:
        ingest_document(db, filename="one.txt", raw_bytes=b"Singular check")
    html_one = client.get("/settings").text
    assert "1 document · 1 conversation" in html_one
    assert "1 documents" not in html_one and "1 conversations" not in html_one

    def full(*args, **kwargs):
        exc = sqlite3.OperationalError("database or disk is full")
        exc.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise exc
    monkeypatch.setattr("app.routes.create_conversation", full)
    assert client.post("/api/conversations", headers={"X-CSRF-Token": token}, json={}).status_code == 507


def test_snapshot_rejects_broken_references_and_index(tmp_path):
    source = tmp_path/"data.sqlite3"
    init_db(source)
    with closing(connect_db(source)) as db:
        ingest_document(db, filename="check.txt", raw_bytes=b"FTS sentinel")
    bad_fk = maintenance.backup(source, tmp_path/"bad_fk.sqlite3")
    with closing(sqlite3.connect(bad_fk)) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("UPDATE document_chunks SET document_id=999")
        db.commit()
    bad_index = maintenance.backup(source, tmp_path/"bad_index.sqlite3")
    with closing(sqlite3.connect(bad_index)) as db:
        db.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('delete-all')")
        db.commit()
    target = tmp_path/"target.sqlite3"
    with pytest.raises(ValueError, match="Foreign key"):
        maintenance.restore(bad_fk, target)
    with pytest.raises(sqlite3.DatabaseError):
        maintenance.restore(bad_index, target)
    assert not target.exists()
