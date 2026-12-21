"""Document upload validation, chunking boundaries, and atomic deletion tests."""

from __future__ import annotations

import io

import pytest

from app.database import connect_db
from app.services.chunking import chunk_text
from app.services.documents import (
    DocumentValidationError,
    delete_document,
    ingest_document,
    list_documents,
)
from tests.conftest import login_client


def test_chunking_handles_short_unicode_and_unbroken_lines():
    # Empty / whitespace
    assert chunk_text("") == []
    assert chunk_text("   \n\t  ") == []

    # Short document
    short = chunk_text("Hello world.", chunk_size=1200, overlap=150)
    assert len(short) == 1
    assert short[0].content == "Hello world."

    # Long unbroken line
    unbroken = "A" * 3000
    chunks = chunk_text(unbroken, chunk_size=1200, overlap=150)
    assert len(chunks) >= 3
    for i, ch in enumerate(chunks):
        assert ch.chunk_index == i
        assert len(ch.content) <= 1200
        assert ch.end_char > ch.start_char

    # Unicode content
    uni = ("日本語テスト café résumé naïve. " * 100).strip()
    u_chunks = chunk_text(uni, chunk_size=400, overlap=50)
    assert len(u_chunks) >= 2
    assert "café" in u_chunks[0].content
    assert "日本語" in u_chunks[0].content


def test_chunking_large_paragraphs_and_final_boundary():
    para1 = "Sentence one about logistics. " * 50
    para2 = "Final tail marker ZZZ999."
    text = f"{para1}\n\n{para2}"
    chunks = chunk_text(text, chunk_size=1200, overlap=150)
    assert len(chunks) >= 2
    assert "ZZZ999" in chunks[-1].content


def test_upload_validation_via_api(client):
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    # Valid .txt
    r_ok = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"Valid synthetic text content."), "notes.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert r_ok.status_code == 201
    assert r_ok.get_json()["document"]["file_ext"] == ".txt"

    # Valid .md
    r_md = client.post(
        "/api/documents",
        data={"file": (io.BytesIO("# Heading\n\nMarkdown café text.".encode("utf-8")), "guide.md")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert r_md.status_code == 201
    assert r_md.get_json()["document"]["file_ext"] == ".md"

    # Invalid extension
    r_ext = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"hello"), "script.exe")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert r_ext.status_code == 400

    # Empty file
    r_empty = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b""), "empty.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert r_empty.status_code == 400

    # Binary content
    r_bin = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"abc\x00def\x00ghi"), "binary.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert r_bin.status_code == 400

    # Invalid UTF-8
    r_utf8 = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"\xff\xfe\xfa\xfb"), "badutf8.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert r_utf8.status_code == 400

    # Oversized (> 1 MiB)
    r_big = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"x" * (1024 * 1024 + 10)), "huge.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert r_big.status_code == 400


def test_delete_document_cleans_chunks_and_fts(app_config):
    from app.database import init_db
    from app.services.retrieval import retrieve_chunks

    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    try:
        doc = ingest_document(
            conn,
            filename="../../unsafe/path/juniper.txt",
            raw_bytes=b"The Juniper release uses dock 47.",
        )
        assert ".." not in doc.original_name
        assert "/" not in doc.original_name
        assert len(retrieve_chunks(conn, "Juniper dock")) == 1

        assert delete_document(conn, doc.id) is True
        assert delete_document(conn, doc.id) is False
        assert list_documents(conn) == []
        assert conn.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0] == 0
        assert retrieve_chunks(conn, "Juniper dock") == []
    finally:
        conn.close()


def test_whitespace_only_document_rejected(app_config):
    from app.database import init_db

    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    try:
        with pytest.raises(DocumentValidationError):
            ingest_document(conn, filename="blank.txt", raw_bytes=b"   \n\n\t ")
    finally:
        conn.close()
