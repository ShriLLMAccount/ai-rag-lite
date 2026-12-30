"""Safe SQLite FTS5 + BM25 retrieval service."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from typing import Protocol

from app.config import DEFAULT_TOP_K, MAX_QUESTION_CHARS, MAX_TOP_K

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_FTS_RESERVED = frozenset({"and", "or", "not", "near"})
_STOP_WORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for",
        "from", "how", "in", "is", "it", "of", "on", "or", "that", "the",
        "this", "to", "was", "what", "when", "where", "which", "who", "why",
        "will", "with", "can", "could", "would", "should", "please", "all", "my", "i", "me", "you",
    }
)
_MAX_QUERY_TERMS = 24
_MAX_TERM_LENGTH = 64


@dataclass(frozen=True)
class RetrievedChunk:
    source_label: str
    document_id: int
    document_title: str
    chunk_id: int
    chunk_index: int
    excerpt: str
    rank_score: float


class RetrievalBackend(Protocol):
    """Protocol for future extensibility (e.g., semantic embeddings or hybrid search)."""

    def retrieve(
        self,
        conn: sqlite3.Connection,
        query: str,
        *,
        top_k: int = DEFAULT_TOP_K,
        document_id: int | None = None,
    ) -> list[RetrievedChunk]:
        ...


def build_safe_fts_query(raw_query: str) -> str | None:
    """Convert arbitrary user input into a bounded, safe FTS5 MATCH expression."""
    if not raw_query:
        return None
    bounded = unicodedata.normalize("NFC", raw_query[:MAX_QUESTION_CHARS])
    raw_tokens = _TOKEN_RE.findall(bounded.lower())
    if not raw_tokens:
        return None

    filtered: list[str] = []
    seen: set[str] = set()
    for token in raw_tokens:
        if len(token) > _MAX_TERM_LENGTH:
            token = token[:_MAX_TERM_LENGTH]
        if token in _FTS_RESERVED or token in _STOP_WORDS:
            continue
        if token in seen:
            continue
        seen.add(token)
        filtered.append(token)
    # Keep both the topic and the final question within the term budget.
    if len(filtered) > _MAX_QUERY_TERMS:
        half = _MAX_QUERY_TERMS // 2
        filtered = filtered[:half] + filtered[-half:]

    # Conservative English number variants, without changing the stored tokenizer.
    for term in tuple(filtered):
        if len(term) >= 4 and term.isascii() and term.isalpha():
            if term.endswith(("ss", "is", "us")):
                continue
            variant = term[:-1] if term.endswith("s") else term + "s"
            if variant not in seen:
                filtered.append(variant)
                seen.add(variant)

    if not filtered:
        return None

    # Quoting every token guarantees FTS5 treats each term strictly as a literal word.
    return " OR ".join(f'"{term}"' for term in filtered)


def retrieve_chunks(
    conn: sqlite3.Connection,
    query: str,
    *,
    top_k: int = DEFAULT_TOP_K,
    document_id: int | None = None,
    document_ids: list[int] | tuple[int, ...] | set[int] | None = None,
) -> list[RetrievedChunk]:
    """Retrieve top-k matching document chunks ranked by BM25 with deterministic ties.

    Scope rules:
    - If ``document_ids`` is provided (not None): restrict strictly to those IDs.
      An empty collection returns ``[]`` immediately (never broadens to all docs).
      For >500 IDs, a temporary table is used to respect SQLite parameter limits.
    - Else if ``document_id`` is provided: restrict to that single document.
    - Else: unrestricted across all documents.
    """
    safe_query = build_safe_fts_query(query)
    if not safe_query:
        return []

    bounded_k = max(1, min(int(top_k), MAX_TOP_K))
    use_temp_table = False
    scoped_ids: list[int] | None = None

    if document_ids is not None:
        unique_ids: list[int] = []
        seen_ids: set[int] = set()
        for raw_id in document_ids:
            if isinstance(raw_id, bool):
                continue
            try:
                int_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if int_id > 0 and int_id not in seen_ids:
                seen_ids.add(int_id)
                unique_ids.append(int_id)
        if not unique_ids:
            return []
        scoped_ids = unique_ids
    elif document_id is not None:
        scoped_ids = [int(document_id)]

    # Sort IDs and scores only. Stream excerpts until k distinct hits, even
    # when many legacy copies occupy the first ranks.
    try:
        if scoped_ids is not None:
            if len(scoped_ids) > 500:
                use_temp_table = True
                conn.execute("DROP TABLE IF EXISTS temp._scope_doc_ids")
                conn.execute("CREATE TEMP TABLE _scope_doc_ids (id INTEGER PRIMARY KEY)")
                conn.executemany(
                    "INSERT INTO temp._scope_doc_ids(id) VALUES (?)",
                    [(did,) for did in scoped_ids],
                )
                rows = conn.execute(
                    """
                    SELECT dc.id AS chunk_id, bm25(chunks_fts) AS rank_score
                    FROM chunks_fts
                    JOIN document_chunks dc ON dc.id = chunks_fts.rowid
                    JOIN temp._scope_doc_ids s ON s.id = dc.document_id
                    WHERE chunks_fts MATCH ?
                    ORDER BY rank_score, dc.document_id, dc.chunk_index
                    """,
                    (safe_query,),
                )
            elif len(scoped_ids) == 1:
                rows = conn.execute(
                    """
                    SELECT dc.id AS chunk_id, bm25(chunks_fts) AS rank_score
                    FROM chunks_fts JOIN document_chunks dc ON dc.id = chunks_fts.rowid
                    WHERE chunks_fts MATCH ? AND dc.document_id = ?
                    ORDER BY rank_score, dc.document_id, dc.chunk_index
                    """,
                    (safe_query, scoped_ids[0]),
                )
            else:
                placeholders = ",".join("?" for _ in scoped_ids)
                rows = conn.execute(
                    f"""
                    SELECT dc.id AS chunk_id, bm25(chunks_fts) AS rank_score
                    FROM chunks_fts JOIN document_chunks dc ON dc.id = chunks_fts.rowid
                    WHERE chunks_fts MATCH ? AND dc.document_id IN ({placeholders})
                    ORDER BY rank_score, dc.document_id, dc.chunk_index
                    """,
                    (safe_query, *scoped_ids),
                )
        else:
            rows = conn.execute(
                """
                SELECT dc.id AS chunk_id, bm25(chunks_fts) AS rank_score
                FROM chunks_fts JOIN document_chunks dc ON dc.id = chunks_fts.rowid
                WHERE chunks_fts MATCH ?
                ORDER BY rank_score, dc.document_id, dc.chunk_index
                """,
                (safe_query,),
            )

        results: list[RetrievedChunk] = []
        seen = set()
        representatives = {}
        for match in rows:
            row = conn.execute(
                """SELECT dc.id AS chunk_id, dc.document_id, d.title AS document_title, d.sha256,
                          dc.chunk_index, dc.content
                   FROM document_chunks dc JOIN documents d ON d.id=dc.document_id
                   WHERE dc.id=?""", (match["chunk_id"],),
            ).fetchone()
            if row is None or row["content"] in seen:
                continue
            # Older databases may contain the same file with different chunk boundaries.
            if representatives.setdefault(row["sha256"], row["document_id"]) != row["document_id"]:
                continue
            seen.add(row["content"])
            idx = len(results) + 1
            results.append(
                RetrievedChunk(
                    source_label=f"S{idx}",
                    document_id=int(row["document_id"]),
                    document_title=str(row["document_title"]),
                    chunk_id=int(row["chunk_id"]),
                    chunk_index=int(row["chunk_index"]),
                    excerpt=str(row["content"]),
                    rank_score=float(match["rank_score"]),
                )
            )
            if idx == bounded_k:
                break
        return results
    finally:
        if use_temp_table:
            try:
                conn.execute("DROP TABLE IF EXISTS temp._scope_doc_ids")
            except sqlite3.Error:
                pass


def revalidate_chunks(
    conn: sqlite3.Connection,
    chunk_ids: list[int],
    *,
    max_chunks: int = MAX_TOP_K,
) -> list[RetrievedChunk]:
    """Re-load explicitly selected chunks from SQLite, skipping any deleted chunks."""
    clean_ids: list[int] = []
    seen: set[int] = set()
    for cid in chunk_ids:
        try:
            int_id = int(cid)
        except (ValueError, TypeError):
            continue
        if int_id <= 0 or int_id in seen:
            continue
        seen.add(int_id)
        clean_ids.append(int_id)
        if len(clean_ids) >= max_chunks:
            break

    if not clean_ids:
        return []

    placeholders = ",".join("?" for _ in clean_ids)
    rows = conn.execute(
        f"""
        SELECT
            dc.id AS chunk_id,
            dc.document_id AS document_id,
            d.title AS document_title,
            dc.chunk_index AS chunk_index,
            dc.content AS content
        FROM document_chunks dc
        JOIN documents d ON d.id = dc.document_id
        WHERE dc.id IN ({placeholders})
        """,
        tuple(clean_ids),
    ).fetchall()

    by_id = {int(row["chunk_id"]): row for row in rows}
    results: list[RetrievedChunk] = []
    label_idx = 1
    for cid in clean_ids:
        row = by_id.get(cid)
        if row is None:
            continue
        results.append(
            RetrievedChunk(
                source_label=f"S{label_idx}",
                document_id=int(row["document_id"]),
                document_title=str(row["document_title"]),
                chunk_id=int(row["chunk_id"]),
                chunk_index=int(row["chunk_index"]),
                excerpt=str(row["content"]),
                rank_score=0.0,
            )
        )
        label_idx += 1
    return results


class FTS5RetrievalBackend:
    """Default SQLite FTS5 + BM25 retrieval implementation."""

    def retrieve(
        self,
        conn: sqlite3.Connection,
        query: str,
        *,
        top_k: int = DEFAULT_TOP_K,
        document_id: int | None = None,
        document_ids: list[int] | tuple[int, ...] | set[int] | None = None,
    ) -> list[RetrievedChunk]:
        return retrieve_chunks(
            conn, query, top_k=top_k, document_id=document_id, document_ids=document_ids
        )
