"""SQLite database connection, FTS5 verification, and versioned schema management."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2


class DatabaseError(Exception):
    """Raised when database initialization or operations fail safely."""


class FTS5UnavailableError(DatabaseError):
    """Raised when the Python SQLite build does not include FTS5."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def verify_fts5_available(conn: sqlite3.Connection | None = None) -> None:
    """Verify SQLite FTS5 extension is compiled and usable."""
    owns_conn = conn is None
    test_conn = conn if conn is not None else sqlite3.connect(":memory:")
    try:
        test_conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._fts5_probe USING fts5(content)")
        test_conn.execute("DROP TABLE IF EXISTS temp._fts5_probe")
    except sqlite3.OperationalError as exc:
        raise FTS5UnavailableError(
            "SQLite FTS5 is not available in this Python build. "
            "ai-rag-lite requires SQLite compiled with ENABLE_FTS5. "
            "On Linux, install a Python/SQLite package built with FTS5 (e.g., python3.11+ "
            "with libsqlite3 >= 3.35). On Windows, use the official python.org 3.11+ installer."
        ) from exc
    finally:
        if owns_conn:
            test_conn.close()


def connect_db(db_path: Path | str, *, existing=False) -> sqlite3.Connection:
    """Open a SQLite connection configured for safety and low memory usage."""
    path_str = str(db_path)
    if path_str != ":memory:":
        parent = Path(path_str).parent
        parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass

    location = Path(path_str).resolve().as_uri() + "?mode=rw" if existing else path_str
    conn = sqlite3.connect(location, uri=existing, timeout=10.0, isolation_level=None)
    conn.create_function("casefold", 1, str.casefold, deterministic=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -4096")  # ~4 MiB page cache cap
    if path_str != ":memory:":
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass
    return conn


_SCHEMA_V1_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        csrf_token TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at)",
    """
    CREATE TABLE IF NOT EXISTS login_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        remote_addr TEXT NOT NULL,
        attempted_at REAL NOT NULL,
        succeeded INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_login_attempts_addr_time ON login_attempts(remote_addr, attempted_at)",
    """
    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_conversations_user_updated ON conversations(user_id, updated_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id INTEGER NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        mode TEXT NOT NULL CHECK (mode IN ('question', 'offline_search', 'ai_answer', 'error')),
        content TEXT NOT NULL,
        provider TEXT,
        model TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_conversation_id ON messages(conversation_id, id ASC)",
    """
    CREATE TABLE IF NOT EXISTS documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        original_name TEXT NOT NULL,
        file_ext TEXT NOT NULL CHECK (file_ext IN ('.txt', '.md')),
        byte_size INTEGER NOT NULL CHECK (byte_size > 0),
        sha256 TEXT NOT NULL,
        content TEXT NOT NULL,
        chunk_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_documents_created_at ON documents(created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS document_chunks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        document_id INTEGER NOT NULL,
        chunk_index INTEGER NOT NULL,
        start_char INTEGER NOT NULL,
        end_char INTEGER NOT NULL,
        content TEXT NOT NULL,
        UNIQUE(document_id, chunk_index),
        FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_document_chunks_doc_id ON document_chunks(document_id, chunk_index ASC)",
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
        content,
        content='document_chunks',
        content_rowid='id',
        tokenize='unicode61 remove_diacritics 2'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS message_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message_id INTEGER NOT NULL,
        document_id INTEGER,
        chunk_id INTEGER,
        source_label TEXT NOT NULL,
        document_title TEXT NOT NULL,
        chunk_index INTEGER NOT NULL,
        excerpt TEXT NOT NULL,
        rank_score REAL,
        FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
        FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE SET NULL,
        FOREIGN KEY (chunk_id) REFERENCES document_chunks(id) ON DELETE SET NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_message_sources_message_id ON message_sources(message_id, id ASC)",
    """
    CREATE TABLE IF NOT EXISTS preferences (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
)

_SCHEMA_V2_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS folders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        parent_id INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (parent_id) REFERENCES folders(id) ON DELETE RESTRICT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_folders_parent_id ON folders(parent_id, name)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_folders_parent_name ON folders(COALESCE(parent_id, 0), name COLLATE NOCASE)",
    "ALTER TABLE documents ADD COLUMN folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL",
    "CREATE INDEX IF NOT EXISTS idx_documents_folder_id ON documents(folder_id)",
    "ALTER TABLE conversations ADD COLUMN scope_mode TEXT NOT NULL DEFAULT 'all' CHECK (scope_mode IN ('all', 'selected'))",
    "ALTER TABLE conversations ADD COLUMN scope_document_ids TEXT",
    "ALTER TABLE messages ADD COLUMN scope_hash TEXT",
)


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(row[1]) == column for row in rows)


def migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Apply backward-compatible schema v2 changes inside an active transaction."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS folders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            parent_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (parent_id) REFERENCES folders(id) ON DELETE RESTRICT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_parent_id ON folders(parent_id, name)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_folders_parent_name "
        "ON folders(COALESCE(parent_id, 0), name COLLATE NOCASE)"
    )
    if not _column_exists(conn, "documents", "folder_id"):
        conn.execute(
            "ALTER TABLE documents ADD COLUMN folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_folder_id ON documents(folder_id)")
    if not _column_exists(conn, "conversations", "scope_mode"):
        conn.execute(
            "ALTER TABLE conversations ADD COLUMN scope_mode TEXT NOT NULL DEFAULT 'all' "
            "CHECK (scope_mode IN ('all', 'selected'))"
        )
    if not _column_exists(conn, "conversations", "scope_document_ids"):
        conn.execute("ALTER TABLE conversations ADD COLUMN scope_document_ids TEXT")
    if not _column_exists(conn, "messages", "scope_hash"):
        conn.execute("ALTER TABLE messages ADD COLUMN scope_hash TEXT")
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
        (2, utc_now_iso()),
    )


def apply_reference_schema(conn: sqlite3.Connection, version: int = SCHEMA_VERSION) -> None:
    """Build a reference in-memory schema matching the given version."""
    for statement in _SCHEMA_V1_STATEMENTS:
        conn.execute(statement)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(sha256)")
    if version >= 2:
        migrate_v1_to_v2(conn)


DEFAULT_PREFERENCES = {
    "provider": "mock",
    "external_inference_enabled": "0",
    "top_k": "4",
    "theme": "light",
    "max_output_tokens": "512",
}


def init_db(
    db_path: Path | str,
    *,
    config: Any = None,
    initial_preferences: dict[str, str] | None = None,
    existing: bool = False,
) -> None:
    """Initialize database schema idempotently and ensure FTS5 support."""
    conn = connect_db(db_path, existing=existing)
    try:
        verify_fts5_available(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        current_version = int(row["v"]) if row and row["v"] is not None else 0

        if current_version > SCHEMA_VERSION:
            raise DatabaseError(
                f"Database schema version {current_version} is newer than supported version {SCHEMA_VERSION}."
            )

        if current_version < 1:
            for statement in _SCHEMA_V1_STATEMENTS:
                conn.execute(statement)
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (1, utc_now_iso()),
            )
            current_version = 1

        now = utc_now_iso()
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(sha256)")

        if current_version < 2:
            migrate_v1_to_v2(conn)
            current_version = 2

        seed_prefs = dict(DEFAULT_PREFERENCES)
        if config is not None and hasattr(config, "get_initial_preferences"):
            seed_prefs.update(config.get_initial_preferences())

        if initial_preferences:
            for k, v in initial_preferences.items():
                if k in DEFAULT_PREFERENCES and v is not None:
                    seed_prefs[k] = str(v)

        for key, value in seed_prefs.items():
            conn.execute(
                "INSERT OR IGNORE INTO preferences(key, value, updated_at) VALUES (?, ?, ?)",
                (key, value, now),
            )
        conn.execute("COMMIT")
    except FTS5UnavailableError:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    except sqlite3.Error as exc:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise DatabaseError(f"Failed to initialize database: {exc}") from exc
    finally:
        conn.close()

    path_str = str(db_path)
    if path_str != ":memory:" and os.name != "nt":
        try:
            os.chmod(path_str, 0o600)
        except OSError:
            pass


def get_preference(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM preferences WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_preference(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key not in DEFAULT_PREFERENCES:
        raise ValueError(f"Unsupported preference key: {key}")
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO preferences(key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (key, value, now),
    )


def get_all_preferences(conn: sqlite3.Connection) -> dict[str, str]:
    prefs = dict(DEFAULT_PREFERENCES)
    rows = conn.execute("SELECT key, value FROM preferences").fetchall()
    for row in rows:
        if row["key"] in prefs:
            prefs[row["key"]] = str(row["value"])
    return prefs
