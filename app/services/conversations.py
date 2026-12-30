"""Persistent conversation, message, and source reference service."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from app.database import utc_now_iso
from app.services.retrieval import RetrievedChunk


class ConversationNotFoundError(ValueError):
    """Raised when a target conversation no longer exists."""


class SourceConflictError(ValueError):
    """Raised when one or more source chunks were deleted or modified."""


@dataclass(frozen=True)
class ConversationSummary:
    id: int
    title: str
    created_at: str
    updated_at: str
    scope_mode: str = "all"
    scope_document_ids: tuple[int, ...] | None = None


def _parse_scope_ids(raw: str | None, scope_mode: str) -> tuple[int, ...] | None:
    if scope_mode != "selected":
        return None
    if not raw:
        return ()
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return ()
    if not isinstance(parsed, list):
        return ()
    clean = sorted({int(x) for x in parsed if isinstance(x, int) and not isinstance(x, bool) and x > 0})
    return tuple(clean)


@dataclass(frozen=True)
class MessageSourceRecord:
    source_label: str
    document_id: int | None
    chunk_id: int | None
    document_title: str
    chunk_index: int
    excerpt: str
    rank_score: float | None


@dataclass(frozen=True)
class MessageRecord:
    id: int
    conversation_id: int
    role: str
    mode: str
    content: str
    provider: str | None
    model: str | None
    created_at: str
    sources: tuple[MessageSourceRecord, ...]


def create_conversation(conn: sqlite3.Connection, user_id: int, title: str = "New conversation") -> ConversationSummary:
    cleaned = title.strip()[:120] or "New conversation"
    now = utc_now_iso()
    cursor = conn.execute(
        "INSERT INTO conversations(user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (user_id, cleaned, now, now),
    )
    return ConversationSummary(id=int(cursor.lastrowid), title=cleaned, created_at=now, updated_at=now)


def list_conversations(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    limit: int = 50,
    offset: int = 0,
    query: str = "",
) -> list[ConversationSummary]:
    bounded_limit = max(1, min(limit, 200))
    bounded_offset = max(0, offset)
    rows = conn.execute(
        """
        SELECT id, title, created_at, updated_at, scope_mode, scope_document_ids
        FROM conversations
        WHERE user_id = ? AND (? = '' OR instr(casefold(title), ?))
        ORDER BY updated_at DESC, id DESC
        LIMIT ? OFFSET ?
        """,
        (user_id, query, query, bounded_limit, bounded_offset),
    ).fetchall()
    return [
        ConversationSummary(
            id=int(row["id"]),
            title=str(row["title"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            scope_mode=str(row["scope_mode"] or "all"),
            scope_document_ids=_parse_scope_ids(row["scope_document_ids"], str(row["scope_mode"] or "all")),
        )
        for row in rows
    ]


def get_conversation(conn: sqlite3.Connection, user_id: int, conversation_id: int) -> ConversationSummary | None:
    row = conn.execute(
        """
        SELECT id, title, created_at, updated_at, scope_mode, scope_document_ids
        FROM conversations
        WHERE id = ? AND user_id = ?
        """,
        (conversation_id, user_id),
    ).fetchone()
    if not row:
        return None
    mode = str(row["scope_mode"] or "all")
    return ConversationSummary(
        id=int(row["id"]),
        title=str(row["title"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        scope_mode=mode,
        scope_document_ids=_parse_scope_ids(row["scope_document_ids"], mode),
    )


def get_conversation_scope(conn: sqlite3.Connection, user_id: int, conversation_id: int) -> dict | None:
    """Return persisted scope snapshot plus counts of active vs deleted documents."""
    conv = get_conversation(conn, user_id, conversation_id)
    if conv is None:
        return None
    total_documents = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
    if conv.scope_mode != "selected":
        return {
            "scope_mode": "all",
            "document_ids": None,
            "active_document_ids": None,
            "missing_count": 0,
            "total_documents": total_documents,
        }
    saved = list(conv.scope_document_ids or ())
    if not saved:
        return {
            "scope_mode": "selected",
            "document_ids": [],
            "active_document_ids": [],
            "missing_count": 0,
            "total_documents": total_documents,
        }
    existing: set[int] = set()
    for i in range(0, len(saved), 500):
        batch = saved[i : i + 500]
        placeholders = ",".join("?" for _ in batch)
        rows = conn.execute(
            f"SELECT id FROM documents WHERE id IN ({placeholders})",
            tuple(batch),
        ).fetchall()
        existing.update(int(r["id"]) for r in rows)
    active = [did for did in saved if did in existing]
    return {
        "scope_mode": "selected",
        "document_ids": saved,
        "active_document_ids": active,
        "missing_count": len(saved) - len(active),
        "total_documents": total_documents,
    }


def set_conversation_scope(
    conn: sqlite3.Connection,
    user_id: int,
    conversation_id: int,
    scope_mode: str,
    document_ids: list[int] | None = None,
) -> dict | None:
    """Persist a stable retrieval scope snapshot on a conversation."""
    if scope_mode not in ("all", "selected"):
        raise ValueError("scope_mode must be 'all' or 'selected'.")
    if scope_mode == "all":
        raw_ids = None
    else:
        clean = sorted({int(d) for d in (document_ids or [])})
        raw_ids = json.dumps(clean)
    cursor = conn.execute(
        "UPDATE conversations SET scope_mode = ?, scope_document_ids = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (scope_mode, raw_ids, utc_now_iso(), conversation_id, user_id),
    )
    if cursor.rowcount == 0:
        return None
    return get_conversation_scope(conn, user_id, conversation_id)


def delete_conversation(conn: sqlite3.Connection, user_id: int, conversation_id: int) -> bool:
    cursor = conn.execute(
        "DELETE FROM conversations WHERE id = ? AND user_id = ?",
        (conversation_id, user_id),
    )
    return cursor.rowcount > 0


def maybe_update_title_from_question(
    conn: sqlite3.Connection,
    user_id: int,
    conversation_id: int,
    question: str,
) -> None:
    row = conn.execute(
        "SELECT title FROM conversations WHERE id = ? AND user_id = ?",
        (conversation_id, user_id),
    ).fetchone()
    if not row:
        return
    if str(row["title"]) == "New conversation":
        new_title = question.strip().replace("\n", " ")[:60]
        if new_title:
            conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (new_title, utc_now_iso(), conversation_id, user_id),
            )


def add_message(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    conversation_id: int,
    role: str,
    mode: str,
    content: str,
    provider: str | None = None,
    model: str | None = None,
    sources: list[RetrievedChunk] | None = None,
    verify_sources: bool = False,
    scope_hash: str | None = None,
) -> int:
    now = utc_now_iso()
    # Offline search owns the transaction for both messages.
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conv_row = conn.execute(
            "SELECT id FROM conversations WHERE id = ? AND user_id = ?",
            (conversation_id, user_id),
        ).fetchone()
        if conv_row is None:
            raise ConversationNotFoundError("Conversation not found.")

        if verify_sources and sources:
            chunk_ids = [src.chunk_id for src in sources]
            placeholders = ",".join("?" for _ in chunk_ids)
            rows = conn.execute(
                f"""
                SELECT dc.id AS chunk_id, dc.document_id AS document_id, dc.content AS content
                FROM document_chunks dc
                JOIN documents d ON d.id = dc.document_id
                WHERE dc.id IN ({placeholders})
                """,
                tuple(chunk_ids),
            ).fetchall()
            found_by_id = {int(r["chunk_id"]): r for r in rows}
            if len(found_by_id) != len(set(chunk_ids)):
                raise SourceConflictError(
                    "One or more source documents were deleted before the result could be saved. The result was discarded."
                )
            for src in sources:
                row = found_by_id.get(src.chunk_id)
                if row is None or int(row["document_id"]) != src.document_id or str(row["content"]) != src.excerpt:
                    raise SourceConflictError(
                        "One or more source documents changed before the result could be saved. The result was discarded."
                    )

        cursor = conn.execute(
            """
            INSERT INTO messages(conversation_id, role, mode, content, provider, model, created_at, scope_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (conversation_id, role, mode, content, provider, model, now, scope_hash),
        )
        message_id = int(cursor.lastrowid)
        if sources:
            for src in sources:
                conn.execute(
                    """
                    INSERT INTO message_sources(
                        message_id, document_id, chunk_id, source_label,
                        document_title, chunk_index, excerpt, rank_score
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message_id,
                        src.document_id,
                        src.chunk_id,
                        src.source_label,
                        src.document_title,
                        src.chunk_index,
                        src.excerpt,
                        src.rank_score,
                    ),
                )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ? AND user_id = ?",
            (now, conversation_id, user_id),
        )
        if owns_transaction:
            conn.execute("COMMIT")
        return message_id
    except Exception:
        if owns_transaction and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def count_messages(
    conn: sqlite3.Connection,
    user_id: int,
    conversation_id: int,
) -> int:
    conv = get_conversation(conn, user_id, conversation_id)
    if conv is None:
        return 0
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM messages WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchone()
    return int(row["cnt"]) if row is not None else 0


def get_messages(
    conn: sqlite3.Connection,
    user_id: int,
    conversation_id: int,
    *,
    limit: int = 200,
    before: int | None = None,
) -> list[MessageRecord]:
    conv = get_conversation(conn, user_id, conversation_id)
    if conv is None:
        return []
    bounded_limit = max(1, min(limit, 500))
    msg_rows = conn.execute(
        """
        SELECT id, conversation_id, role, mode, content, provider, model, created_at
        FROM (
            SELECT id, conversation_id, role, mode, content, provider, model, created_at
            FROM messages
            WHERE conversation_id = ? AND id <= ?
            ORDER BY id DESC
            LIMIT ?
        )
        ORDER BY id ASC
        """,
        (conversation_id, before - 1 if before else 2**63 - 1, bounded_limit),
    ).fetchall()
    if not msg_rows:
        return []

    msg_ids = [int(row["id"]) for row in msg_rows]
    placeholders = ",".join("?" for _ in msg_ids)
    src_rows = conn.execute(
        f"""
        SELECT message_id, source_label, document_id, chunk_id,
               document_title, chunk_index, excerpt, rank_score
        FROM message_sources
        WHERE message_id IN ({placeholders})
        ORDER BY id ASC
        """,
        tuple(msg_ids),
    ).fetchall()

    sources_by_msg: dict[int, list[MessageSourceRecord]] = {}
    for row in src_rows:
        mid = int(row["message_id"])
        sources_by_msg.setdefault(mid, []).append(
            MessageSourceRecord(
                source_label=str(row["source_label"]),
                document_id=int(row["document_id"]) if row["document_id"] is not None else None,
                chunk_id=int(row["chunk_id"]) if row["chunk_id"] is not None else None,
                document_title=str(row["document_title"]),
                chunk_index=int(row["chunk_index"]),
                excerpt=str(row["excerpt"]),
                rank_score=float(row["rank_score"]) if row["rank_score"] is not None else None,
            )
        )

    return [
        MessageRecord(
            id=int(row["id"]),
            conversation_id=int(row["conversation_id"]),
            role=str(row["role"]),
            mode=str(row["mode"]),
            content=str(row["content"]),
            provider=str(row["provider"]) if row["provider"] is not None else None,
            model=str(row["model"]) if row["model"] is not None else None,
            created_at=str(row["created_at"]),
            sources=tuple(sources_by_msg.get(int(row["id"]), [])),
        )
        for row in msg_rows
    ]
