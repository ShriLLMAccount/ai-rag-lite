"""Document validation, transactional ingestion, listing, and deletion."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import unicodedata
from dataclasses import dataclass

from app.config import ALLOWED_EXTENSIONS, DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE, MAX_UPLOAD_BYTES
from app.database import utc_now_iso
from app.services.chunking import chunk_text

_DISPLAY_NAME_RE = re.compile(r"[^\w.\- ]+", re.UNICODE)


class DocumentValidationError(ValueError):
    """Raised when an uploaded document fails validation."""


class DuplicateDocumentError(DocumentValidationError):
    """Identical bytes are already stored."""


@dataclass(frozen=True)
class DocumentSummary:
    id: int
    title: str
    original_name: str
    file_ext: str
    byte_size: int
    chunk_count: int
    created_at: str


def _sanitize_display_name(raw_name: str) -> str:
    """Create a safe display label from an untrusted filename (never used as a path)."""
    base = os.path.basename(raw_name.replace("\\", "/")).strip()
    cleaned = _DISPLAY_NAME_RE.sub("_", base).strip(" ._")
    if not cleaned:
        return "document.txt"
    return cleaned[:120]


def _looks_binary(raw_bytes: bytes) -> bool:
    if b"\x00" in raw_bytes:
        return True
    sample = raw_bytes[:8192]
    if not sample:
        return False
    control_count = sum(1 for b in sample if b < 32 and b not in (9, 10, 13))
    return (control_count / len(sample)) > 0.05


def validate_document_upload(
    filename: str,
    raw_bytes: bytes,
    *,
    max_upload_bytes: int = MAX_UPLOAD_BYTES,
) -> tuple[str, str, str]:
    """Validate extension, size, encoding, and content.

    Returns (sanitized_name, file_ext, decoded_text).
    """
    if not filename or not filename.strip():
        raise DocumentValidationError("A filename is required.")

    sanitized_name = _sanitize_display_name(filename)
    _, ext = os.path.splitext(filename.strip().lower())
    if ext not in ALLOWED_EXTENSIONS:
        allowed_str = ", ".join(ALLOWED_EXTENSIONS)
        raise DocumentValidationError(f"Unsupported file type. Allowed extensions: {allowed_str}.")

    if not raw_bytes:
        raise DocumentValidationError("Uploaded file is empty.")
    if len(raw_bytes) > max_upload_bytes:
        raise DocumentValidationError(
            f"File exceeds the maximum allowed size of {max_upload_bytes // 1024} KiB."
        )
    if _looks_binary(raw_bytes):
        raise DocumentValidationError("Binary files are not supported.")

    try:
        text = unicodedata.normalize("NFC", raw_bytes.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise DocumentValidationError("File must be valid UTF-8 encoded text.") from exc

    # Normalize line endings deterministically.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise DocumentValidationError("Document contains no readable text.")

    return sanitized_name, ext, text


def ingest_document(
    conn: sqlite3.Connection,
    *,
    filename: str,
    raw_bytes: bytes,
    title: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
    max_upload_bytes: int = MAX_UPLOAD_BYTES,
) -> DocumentSummary:
    """Validate and atomically store a document, its chunks, and FTS5 entries."""
    sanitized_name, ext, text = validate_document_upload(
        filename,
        raw_bytes,
        max_upload_bytes=max_upload_bytes,
    )
    chunks = chunk_text(text, chunk_size=chunk_size, overlap=chunk_overlap)
    if not chunks:
        raise DocumentValidationError("Document contains no indexable text chunks.")

    doc_title = (title or "").strip()[:120] or os.path.splitext(sanitized_name)[0] or sanitized_name
    digest = hashlib.sha256(raw_bytes).hexdigest()
    now = utc_now_iso()

    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            "SELECT id, title FROM documents WHERE sha256 = ? ORDER BY id LIMIT 1", (digest,)
        ).fetchone()
        if existing:
            raise DuplicateDocumentError(
                f"Identical content already exists in {existing['title']} (#{existing['id']})."
            )
        cursor = conn.execute(
            """
            INSERT INTO documents(title, original_name, file_ext, byte_size, sha256, content, chunk_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (doc_title, sanitized_name, ext, len(raw_bytes), digest, text, len(chunks), now),
        )
        doc_id = int(cursor.lastrowid)

        for chunk in chunks:
            c_cur = conn.execute(
                """
                INSERT INTO document_chunks(document_id, chunk_index, start_char, end_char, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_id, chunk.chunk_index, chunk.start_char, chunk.end_char, chunk.content),
            )
            chunk_id = int(c_cur.lastrowid)
            conn.execute(
                "INSERT INTO chunks_fts(rowid, content) VALUES (?, ?)",
                (chunk_id, chunk.content),
            )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise

    return DocumentSummary(
        id=doc_id,
        title=doc_title,
        original_name=sanitized_name,
        file_ext=ext,
        byte_size=len(raw_bytes),
        chunk_count=len(chunks),
        created_at=now,
    )


def list_documents(conn: sqlite3.Connection, *, limit: int = 100, offset: int = 0, query: str = "") -> list[DocumentSummary]:
    """List documents without loading full document text into memory."""
    bounded_limit = max(1, min(limit, 500))
    bounded_offset = max(0, offset)
    rows = conn.execute(
        """
        SELECT id, title, original_name, file_ext, byte_size, chunk_count, created_at
        FROM documents
        WHERE ? = '' OR instr(casefold(title), ?) OR instr(casefold(original_name), ?)
        ORDER BY created_at DESC, id DESC
        LIMIT ? OFFSET ?
        """,
        (query, query, query, bounded_limit, bounded_offset),
    ).fetchall()
    return [
        DocumentSummary(
            id=int(row["id"]),
            title=str(row["title"]),
            original_name=str(row["original_name"]),
            file_ext=str(row["file_ext"]),
            byte_size=int(row["byte_size"]),
            chunk_count=int(row["chunk_count"]),
            created_at=str(row["created_at"]),
        )
        for row in rows
    ]


def get_document_summary(conn: sqlite3.Connection, document_id: int) -> DocumentSummary | None:
    row = conn.execute(
        """
        SELECT id, title, original_name, file_ext, byte_size, chunk_count, created_at
        FROM documents
        WHERE id = ?
        """,
        (document_id,),
    ).fetchone()
    if not row:
        return None
    return DocumentSummary(
        id=int(row["id"]),
        title=str(row["title"]),
        original_name=str(row["original_name"]),
        file_ext=str(row["file_ext"]),
        byte_size=int(row["byte_size"]),
        chunk_count=int(row["chunk_count"]),
        created_at=str(row["created_at"]),
    )


def delete_document(conn: sqlite3.Connection, document_id: int, *, purge_excerpts: bool = False) -> bool:
    """Atomically remove a document, its chunks, and its FTS5 search entries."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        exists = conn.execute("SELECT 1 FROM documents WHERE id = ?", (document_id,)).fetchone()
        if not exists:
            conn.execute("ROLLBACK")
            return False

        # Explicitly delete from external-content FTS5 before cascading delete on document_chunks.
        chunk_rows = conn.execute(
            "SELECT id, content FROM document_chunks WHERE document_id = ?",
            (document_id,),
        ).fetchall()
        for row in chunk_rows:
            conn.execute(
                "INSERT INTO chunks_fts(chunks_fts, rowid, content) VALUES ('delete', ?, ?)",
                (int(row["id"]), str(row["content"])),
            )

        if purge_excerpts:
            conn.execute("DELETE FROM message_sources WHERE document_id = ?", (document_id,))
        conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        conn.execute("COMMIT")
        return True
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
