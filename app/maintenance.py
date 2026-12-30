"""Portable SQLite snapshots and offline replacement for a single instance."""
import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.config import APP_VERSION
from app.database import SCHEMA_VERSION, apply_reference_schema, migrate_v1_to_v2


@contextmanager
def exclusive(directory):
    """Cooperative lock held for the lifetime of Waitress or offline maintenance."""
    with (directory / ".instance.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Stop the application and other maintenance commands first.") from exc
        yield


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def validate(db, *, portable=False, allow_legacy_v1=False):
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Foreign key check failed.")
    version = db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
    if version != SCHEMA_VERSION and not (allow_legacy_v1 and version == 1):
        raise ValueError("Unsupported schema version.")
    with closing(sqlite3.connect(":memory:")) as reference:
        apply_reference_schema(reference, version=version)
        sql = "SELECT name,sql FROM sqlite_master WHERE type IN ('table','trigger','view')"
        def structure(conn):
            return {name: " ".join(ddl.split()) for name, ddl in conn.execute(sql)}
        schema = structure(db)
        schema.pop("snapshot_info", None)
        if schema != structure(reference):
            raise ValueError("Database structure does not match this application.")
    if portable:
        info = db.execute("SELECT schema_version,app_version,created FROM snapshot_info").fetchall()
        if len(info) != 1 or info[0][0] != version or not all(info[0]):
            raise ValueError("Invalid snapshot metadata.")
    # rank=1 compares the FTS index against its external content table.
    db.execute("INSERT INTO chunks_fts(chunks_fts,rank) VALUES('integrity-check',1)")
    db.commit()
    return version


@contextmanager
def stage(source, directory):
    if not source.is_file() or not source.stat().st_size:
        raise ValueError("Source database is missing or empty.")
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp) / "stage.sqlite3"
        path.touch(mode=0o600)
        with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(path)) as db:
                src.backup(db)
                db.execute("PRAGMA journal_mode=DELETE")
        yield path


def backup(source: Path, destination: Path):
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Destination already exists.")
    with stage(source, destination.parent) as path:
        with closing(sqlite3.connect(path)) as db:
            validate(db)
            db.execute("PRAGMA secure_delete=ON")
            db.execute("DELETE FROM sessions")
            db.execute("CREATE TABLE snapshot_info(schema_version INTEGER, app_version TEXT, created TEXT)")
            db.execute("INSERT INTO snapshot_info VALUES(?,?,?)", (SCHEMA_VERSION, APP_VERSION, stamp()))
            db.commit()
            validate(db, portable=True)
        # Same filesystem, exclusive publication even if another writer raced us.
        os.link(path, destination)
    return destination


def verify_file(path):
    with closing(sqlite3.connect(path)) as db:
        return validate(db)


def restore(source: Path, target: Path, *, replace=False):
    with exclusive(target.parent):
        if target.is_symlink() or source.resolve() == target.resolve():
            raise ValueError("Choose a different, regular target.")
        exists = target.exists()
        if exists and not replace:
            raise ValueError("Existing database protected. Confirm with --replace.")
        with stage(source, target.parent) as path:
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA foreign_keys = ON")
                version = validate(db, portable=True, allow_legacy_v1=True)
                if version < SCHEMA_VERSION:
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        migrate_v1_to_v2(db)
                        db.execute("COMMIT")
                    except Exception:
                        try:
                            db.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                db.execute("DROP TABLE snapshot_info")
                db.execute("DELETE FROM sessions")
                db.commit()
                validate(db)
            recovery = None
            rollback = path.parent / "original.sqlite3"
            if exists:
                # Let SQLite checkpoint and retire sidecars. Never unlink a live WAL.
                with closing(sqlite3.connect(target, timeout=1)) as db:
                    if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                        raise RuntimeError("Cannot checkpoint the existing database.")
                recovery = target.with_name(f"recovery-{stamp()}.sqlite3")
                backup(target, recovery)
                os.link(target, rollback)
            if any(Path(str(target)+suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                raise RuntimeError("Unexpected SQLite sidecars. Check for other writers.")
            os.replace(path, target)
            try:
                verify_file(target)
            except BaseException:
                if exists:
                    os.replace(rollback, target)
                else:
                    target.unlink()
                raise
            return recovery
