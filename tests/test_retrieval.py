"""FTS5 + BM25 retrieval tests."""

from __future__ import annotations

from app.database import connect_db, init_db
from app.services.documents import ingest_document
from app.services.retrieval import build_safe_fts_query, retrieve_chunks


def test_safe_query_sanitization():
    assert build_safe_fts_query("") is None
    assert build_safe_fts_query("!!! ??? ***") is None
    assert build_safe_fts_query("AND OR NOT NEAR") is None

    q = build_safe_fts_query('Juniper: "dock" AND (47) NOT 99 NEAR*')
    assert q is not None
    assert "AND" not in q
    assert "NOT" not in q
    assert "NEAR" not in q
    assert '"juniper"' in q
    assert '"dock"' in q
    assert '"47"' in q


def test_ranking_document_scope_and_empty_results(app_config):
    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    try:
        d1 = ingest_document(
            conn,
            filename="shipping.txt",
            raw_bytes=b"The Juniper release uses dock 47. Juniper cargo arrives Monday.",
        )
        d2 = ingest_document(
            conn,
            filename="kitchen.txt",
            raw_bytes=b"Recipe notes: boil water for pasta and add basil leaves.",
        )
        ingest_document(
            conn,
            filename="other.txt",
            raw_bytes=b"General release notes without vessel codes.",
        )

        # Relevant ranking
        results = retrieve_chunks(conn, "Which dock does Juniper use?", top_k=4)
        assert len(results) >= 1
        assert results[0].document_id == d1.id
        assert results[0].source_label == "S1"
        assert "dock 47" in results[0].excerpt

        # Document-specific scope
        scoped = retrieve_chunks(conn, "Juniper", top_k=4, document_id=d2.id)
        assert scoped == []
        scoped_hit = retrieve_chunks(conn, "basil", top_k=4, document_id=d2.id)
        assert len(scoped_hit) == 1
        assert scoped_hit[0].document_id == d2.id

        # No matches
        assert retrieve_chunks(conn, "quantum unicorn teleportation") == []

        # Special FTS operator characters do not raise errors
        assert isinstance(retrieve_chunks(conn, '"""(((NEAR/3 * - + ^)))'), list)
    finally:
        conn.close()
