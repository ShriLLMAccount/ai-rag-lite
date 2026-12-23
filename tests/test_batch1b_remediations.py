"""Regression tests for Batch 1B correctness, privacy, and reliability remediations."""

from __future__ import annotations

import http.client
import io
import json
import sqlite3
import threading
import urllib.request
from pathlib import Path

import pytest

from app import create_app
from app.auth import create_or_reset_owner
from app.config import AppConfig
from app.database import DEFAULT_PREFERENCES, connect_db, get_all_preferences, init_db
from app.providers.base import (
    InferenceProvider,
    InferenceRequest,
    InferenceResponse,
    ProviderNetworkError,
    ProviderResponseError,
    ProviderStatus,
)
from app.providers.gemini import GeminiProvider, _NoRedirectHandler
from app.providers.mock import MockProvider
from app.providers.registry import ProviderRegistry
from app.services.context_builder import BuiltContext, TransmittedExcerpt
from app.services.conversations import add_message, count_messages, get_messages
from app.services.documents import ingest_document
from tests.conftest import OWNER_PASSWORD, OWNER_USERNAME, login_client


class _FakeHttpResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            return self._body
        return self._body[:n]

    def close(self) -> None:
        pass


def test_init_db_isolation_and_configured_preferences(tmp_path: Path, monkeypatch):
    """F-06 & F-10: init_db without config never calls AppConfig.from_env and uses safe defaults."""
    def _fail_from_env(*args, **kwargs):
        raise AssertionError("init_db must not call AppConfig.from_env()")

    monkeypatch.setattr(AppConfig, "from_env", classmethod(_fail_from_env))

    isolated_db = tmp_path / "isolated" / "test.sqlite3"
    init_db(isolated_db)

    conn = connect_db(isolated_db)
    try:
        prefs = get_all_preferences(conn)
        assert prefs == DEFAULT_PREFERENCES
    finally:
        conn.close()

    custom_cfg = AppConfig(
        data_dir=tmp_path / "cfg_data",
        db_path=tmp_path / "cfg_data" / "cfg.sqlite3",
        secret_key="test-secret-" + "x" * 32,
        default_top_k=3,
        max_output_tokens=768,
        testing=True,
    )
    init_db(custom_cfg.db_path, config=custom_cfg)
    conn2 = connect_db(custom_cfg.db_path)
    try:
        prefs2 = get_all_preferences(conn2)
        assert prefs2["top_k"] == "3"
        assert prefs2["max_output_tokens"] == "768"
        assert prefs2["provider"] == "mock"
        assert prefs2["external_inference_enabled"] == "0"
    finally:
        conn2.close()


def test_mid_transaction_document_ingestion_rollback(tmp_path: Path):
    """F-10: Mid-transaction failure during chunk insertion rolls back document, chunks, and FTS5."""
    db_path = tmp_path / "rollback.sqlite3"
    init_db(db_path)
    conn = connect_db(db_path)
    try:
        conn.execute(
            """
            CREATE TRIGGER fail_chunk_insert
            BEFORE INSERT ON document_chunks
            BEGIN
                SELECT RAISE(ABORT, 'injected mid-transaction failure');
            END;
            """
        )
        with pytest.raises(sqlite3.Error, match="injected mid-transaction failure"):
            ingest_document(
                conn,
                filename="notes.txt",
                raw_bytes=b"This document has valid text that should roll back completely.",
            )

        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 0
        assert conn.in_transaction is False
    finally:
        conn.close()


def test_conversation_history_newest_200_and_omission_indicator(app_config, client):
    """F-01: Newest 200 messages returned in chronological order; older messages preserved and indicated."""
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    conv_id = client.post("/api/conversations", json={"title": "Long chat"}, headers=hdr).get_json()["conversation"]["id"]
    conn = connect_db(app_config.db_path)
    try:
        for i in range(205):
            add_message(
                conn,
                user_id=1,
                conversation_id=conv_id,
                role="user" if i % 2 == 0 else "assistant",
                mode="question" if i % 2 == 0 else "offline_search",
                content=f"msg-{i:03d}",
            )
        assert count_messages(conn, 1, conv_id) == 205
        msgs = get_messages(conn, 1, conv_id)
        assert len(msgs) == 200
        assert msgs[0].content == "msg-005"
        assert msgs[-1].content == "msg-204"
    finally:
        conn.close()

    api_resp = client.get(f"/api/conversations/{conv_id}")
    assert api_resp.status_code == 200
    data = api_resp.get_json()
    assert len(data["messages"]) == 200
    assert data["messages"][0]["content"] == "msg-005"
    assert data["messages"][-1]["content"] == "msg-204"
    assert data["total_messages"] == 205
    assert data["omitted_messages"] == 5

    html_resp = client.get(f"/?conversation_id={conv_id}")
    assert html_resp.status_code == 200
    html = html_resp.get_data(as_text=True)
    assert "5 older messages omitted from display" in html
    assert "msg-005" in html
    assert "msg-204" in html
    assert "msg-000" not in html



def test_inference_settings_consistency_and_zero_provider_calls(tmp_path: Path):
    """Settings changes or conflicting provider fields after preview are rejected with zero provider calls."""
    call_count = 0

    class _CountingGeminiProvider(InferenceProvider):
        name = "gemini"
        display_name = "Google Gemini API"
        is_external = True

        def status(self) -> ProviderStatus:
            return ProviderStatus(
                name="gemini",
                display_name="Google Gemini API",
                is_external=True,
                configured=True,
                model="gemini-2.5-flash",
                note="Configured",
            )

        def generate(self, request) -> InferenceResponse:
            nonlocal call_count
            call_count += 1
            return InferenceResponse(text="Answer [S1]", provider="gemini", model="gemini-2.5-flash", cited_labels=("S1",))

    cfg = AppConfig(
        data_dir=tmp_path / "settings_data",
        db_path=tmp_path / "settings_data" / "app.sqlite3",
        secret_key="test-secret-" + "s" * 32,
        gemini_api_key="AIzaFakeKey123456",
        gemini_model="gemini-2.5-flash",
        testing=True,
    )
    init_db(cfg.db_path, config=cfg)
    conn = connect_db(cfg.db_path)
    create_or_reset_owner(conn, OWNER_USERNAME, OWNER_PASSWORD)
    conn.close()

    registry = ProviderRegistry({"mock": MockProvider(), "gemini": _CountingGeminiProvider()})
    app = create_app(cfg, registry=registry)
    client = app.test_client()
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    assert client.post(
        "/api/settings",
        json={"external_inference_enabled": True, "provider": "gemini", "max_output_tokens": 512},
        headers=hdr,
    ).status_code == 200

    client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"Juniper uses dock 47."), "juniper.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    search = client.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv_id = search["conversation"]["id"]
    chunk_ids = [s["chunk_id"] for s in search["sources"]]

    def _make_preview() -> str:
        r = client.post(
            "/api/inference/preview",
            json={"conversation_id": conv_id, "question": "Which dock?", "provider": "gemini", "chunk_ids": chunk_ids},
            headers=hdr,
        )
        assert r.status_code == 200
        return r.get_json()["preview"]["preview_id"]

    # A. Switch provider from gemini to mock after preview -> 409, zero calls
    pid_a = _make_preview()
    assert client.post("/api/settings", json={"provider": "mock"}, headers=hdr).status_code == 200
    conf_a = client.post(
        "/api/inference/confirm",
        json={"preview_id": pid_a, "confirmed": True, "request_id": "set-a"},
        headers=hdr,
    )
    assert conf_a.status_code == 409
    assert call_count == 0

    assert client.post("/api/settings", json={"provider": "gemini"}, headers=hdr).status_code == 200

    # B. Conflicting provider field in confirm payload -> 409, zero calls
    pid_b = _make_preview()
    conf_b = client.post(
        "/api/inference/confirm",
        json={"preview_id": pid_b, "provider": "mock", "confirmed": True, "request_id": "set-b"},
        headers=hdr,
    )
    assert conf_b.status_code == 409
    assert call_count == 0

    # C. Reduce max_output_tokens after preview -> 409, zero calls
    pid_c = _make_preview()
    assert client.post("/api/settings", json={"max_output_tokens": 128}, headers=hdr).status_code == 200
    conf_c = client.post(
        "/api/inference/confirm",
        json={"preview_id": pid_c, "provider": "gemini", "confirmed": True, "request_id": "set-c"},
        headers=hdr,
    )
    assert conf_c.status_code == 409
    assert call_count == 0

    # D. Disable external inference after preview -> 403, zero calls
    pid_d = _make_preview()
    assert client.post("/api/settings", json={"external_inference_enabled": False}, headers=hdr).status_code == 200
    conf_d = client.post(
        "/api/inference/confirm",
        json={"preview_id": pid_d, "provider": "gemini", "confirmed": True, "request_id": "set-d"},
        headers=hdr,
    )
    assert conf_d.status_code == 403


def test_concurrent_deletion_during_inference_success_and_error(tmp_path: Path):
    """F-03: Concurrent deletion of doc/conversation during inference returns 404/409, never 500 or recreates."""
    hook_action = {"fn": None, "in_tx_during_generate": None}

    class _HookMockProvider(InferenceProvider):
        name = "mock"
        display_name = "Hook Mock"
        is_external = False

        def status(self) -> ProviderStatus:
            return ProviderStatus(
                name="mock",
                display_name="Hook Mock",
                is_external=False,
                configured=True,
                model="mock-hook",
                note="Test",
            )

        def generate(self, request) -> InferenceResponse:
            c = connect_db(cfg.db_path)
            try:
                hook_action["in_tx_during_generate"] = c.in_transaction
            finally:
                c.close()
            if hook_action["fn"] is not None:
                return hook_action["fn"]()
            return InferenceResponse(text="Dock 47 [S1]", provider="mock", model="mock-hook", cited_labels=("S1",))

    cfg = AppConfig(
        data_dir=tmp_path / "conc_del_data",
        db_path=tmp_path / "conc_del_data" / "app.sqlite3",
        secret_key="test-secret-" + "d" * 32,
        testing=True,
    )
    init_db(cfg.db_path, config=cfg)
    conn = connect_db(cfg.db_path)
    create_or_reset_owner(conn, OWNER_USERNAME, OWNER_PASSWORD)
    conn.close()

    registry = ProviderRegistry({"mock": _HookMockProvider()})
    app = create_app(cfg, registry=registry)
    client = app.test_client()
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    # Case 1: Delete document during successful inference -> 409 JSON, doc not recreated
    doc1 = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"Juniper uses dock 47."), "j1.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    ).get_json()["document"]
    s1 = client.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv1_id = s1["conversation"]["id"]
    cids1 = [s["chunk_id"] for s in s1["sources"]]
    prev1 = client.post(
        "/api/inference/preview",
        json={"conversation_id": conv1_id, "question": "Which dock?", "provider": "mock", "chunk_ids": cids1},
        headers=hdr,
    ).get_json()["preview"]["preview_id"]

    def _delete_doc_mid_inference():
        assert client.delete(f"/api/documents/{doc1['id']}", headers=hdr).status_code == 200
        return InferenceResponse(text="Dock 47 [S1]", provider="mock", model="mock-hook", cited_labels=("S1",))

    hook_action["fn"] = _delete_doc_mid_inference
    res1 = client.post(
        "/api/inference/confirm",
        json={"preview_id": prev1, "confirmed": True, "request_id": "del-doc-1"},
        headers=hdr,
    )
    assert res1.status_code == 409
    assert hook_action["in_tx_during_generate"] is False
    assert client.get("/api/documents").get_json()["documents"] == []
    msgs1 = client.get(f"/api/conversations/{conv1_id}").get_json()["messages"]
    assert all(m["mode"] != "ai_answer" for m in msgs1)

    # Case 2: Delete conversation during successful inference -> 404 JSON, conv not recreated
    doc2 = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"Juniper uses dock 47."), "j2.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    ).get_json()["document"]
    s2 = client.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv2_id = s2["conversation"]["id"]
    cids2 = [s["chunk_id"] for s in s2["sources"]]
    prev2 = client.post(
        "/api/inference/preview",
        json={"conversation_id": conv2_id, "question": "Which dock?", "provider": "mock", "chunk_ids": cids2},
        headers=hdr,
    ).get_json()["preview"]["preview_id"]

    def _delete_conv_mid_success():
        assert client.delete(f"/api/conversations/{conv2_id}", headers=hdr).status_code == 200
        return InferenceResponse(text="Dock 47 [S1]", provider="mock", model="mock-hook", cited_labels=("S1",))

    hook_action["fn"] = _delete_conv_mid_success
    res2 = client.post(
        "/api/inference/confirm",
        json={"preview_id": prev2, "confirmed": True, "request_id": "del-conv-2"},
        headers=hdr,
    )
    assert res2.status_code == 404
    assert client.get(f"/api/conversations/{conv2_id}").status_code == 404

    # Case 3: Delete conversation during failed inference -> 404 JSON, conv not recreated
    s3 = client.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv3_id = s3["conversation"]["id"]
    cids3 = [s["chunk_id"] for s in s3["sources"]]
    prev3 = client.post(
        "/api/inference/preview",
        json={"conversation_id": conv3_id, "question": "Which dock?", "provider": "mock", "chunk_ids": cids3},
        headers=hdr,
    ).get_json()["preview"]["preview_id"]

    def _delete_conv_mid_error():
        assert client.delete(f"/api/conversations/{conv3_id}", headers=hdr).status_code == 200
        raise ProviderNetworkError("Simulated network failure")

    hook_action["fn"] = _delete_conv_mid_error
    res3 = client.post(
        "/api/inference/confirm",
        json={"preview_id": prev3, "confirmed": True, "request_id": "del-conv-3"},
        headers=hdr,
    )
    assert res3.status_code == 404
    assert client.get(f"/api/conversations/{conv3_id}").status_code == 404
    assert doc2["id"] > 0



def test_concurrent_inference_refusal_and_lock_release(tmp_path: Path):
    """F-09 & F-10: Concurrent inference is refused with 409 and lock is released on completion."""
    started = threading.Event()
    release = threading.Event()
    should_block = {"active": True}

    class _BlockingProvider(InferenceProvider):
        name = "mock"
        display_name = "Blocking Mock"
        is_external = False

        def status(self) -> ProviderStatus:
            return ProviderStatus(
                name="mock",
                display_name="Blocking Mock",
                is_external=False,
                configured=True,
                model="mock-blocking",
                note="Test",
            )

        def generate(self, request) -> InferenceResponse:
            if should_block["active"]:
                started.set()
                assert release.wait(timeout=5.0)
            return InferenceResponse(text="Dock 47 [S1]", provider="mock", model="mock-blocking", cited_labels=("S1",))

    cfg = AppConfig(
        data_dir=tmp_path / "lock_data",
        db_path=tmp_path / "lock_data" / "app.sqlite3",
        secret_key="test-secret-" + "l" * 32,
        testing=True,
    )
    init_db(cfg.db_path, config=cfg)
    conn = connect_db(cfg.db_path)
    create_or_reset_owner(conn, OWNER_USERNAME, OWNER_PASSWORD)
    conn.close()

    app = create_app(cfg, registry=ProviderRegistry({"mock": _BlockingProvider()}))
    client1 = app.test_client()
    csrf = login_client(client1)
    hdr = {"X-CSRF-Token": csrf}

    client1.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"Juniper uses dock 47."), "j.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    s = client1.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv_id = s["conversation"]["id"]
    cids = [src["chunk_id"] for src in s["sources"]]

    def _preview():
        return client1.post(
            "/api/inference/preview",
            json={"conversation_id": conv_id, "question": "Which dock?", "provider": "mock", "chunk_ids": cids},
            headers=hdr,
        ).get_json()["preview"]["preview_id"]

    pid1 = _preview()
    pid2 = _preview()
    pid3 = _preview()

    results: dict[str, int] = {}

    def _run_first():
        c = app.test_client()
        csrf_c = login_client(c)
        r = c.post(
            "/api/inference/confirm",
            json={"preview_id": pid1, "confirmed": True, "request_id": "lock-1"},
            headers={"X-CSRF-Token": csrf_c},
        )
        results["first"] = r.status_code

    t1 = threading.Thread(target=_run_first)
    t1.start()
    assert started.wait(timeout=5.0)

    # Concurrent request while t1 holds inference_lock must be refused with 409
    r2 = client1.post(
        "/api/inference/confirm",
        json={"preview_id": pid2, "confirmed": True, "request_id": "lock-2"},
        headers=hdr,
    )
    assert r2.status_code == 409

    release.set()
    t1.join(timeout=5.0)
    assert results["first"] == 200

    # Subsequent request succeeds -> lock was properly released
    should_block["active"] = False
    r3 = client1.post(
        "/api/inference/confirm",
        json={"preview_id": pid3, "confirmed": True, "request_id": "lock-3"},
        headers=hdr,
    )
    assert r3.status_code == 200


def test_gemini_incomplete_http_bad_status_and_max_tokens_truncation(tmp_path: Path):
    """F-04 & F-09: IncompleteRead/BadStatusLine raise ProviderNetworkError; MAX_TOKENS sets truncated warning."""
    secret = "AIzaSecretTestKey999"

    def _incomplete_transport(req, timeout):
        raise http.client.IncompleteRead(b"partial", expected=100)

    def _bad_status_transport(req, timeout):
        raise http.client.BadStatusLine(f"INVALID {secret}")

    p_inc = GeminiProvider(api_key=secret, model="gemini-2.5-flash", transport=_incomplete_transport)
    p_bad = GeminiProvider(api_key=secret, model="gemini-2.5-flash", transport=_bad_status_transport)

    ctx = BuiltContext(
        question="Which dock?",
        system_instruction="sys",
        prompt_text="prompt",
        excerpts=(TransmittedExcerpt(source_label="S1", chunk_id=1, excerpt="dock 47"),),
        evidence_char_count=7,
    )
    req = InferenceRequest(context=ctx, max_output_tokens=128, timeout_seconds=10)

    with pytest.raises(ProviderNetworkError) as exc_inc:
        p_inc.generate(req)
    assert secret not in str(exc_inc.value)

    with pytest.raises(ProviderNetworkError) as exc_bad:
        p_bad.generate(req)
    assert secret not in str(exc_bad.value)

    def _truncated_transport(req_http, timeout):
        body = json.dumps({
            "candidates": [
                {
                    "finishReason": "MAX_TOKENS",
                    "content": {"parts": [{"text": "The Juniper release uses dock [S1]"}]},
                }
            ]
        }).encode("utf-8")
        return _FakeHttpResponse(body)

    cfg = AppConfig(
        data_dir=tmp_path / "trunc_data",
        db_path=tmp_path / "trunc_data" / "app.sqlite3",
        secret_key="test-secret-" + "t" * 32,
        gemini_api_key=secret,
        gemini_model="gemini-2.5-flash",
        testing=True,
    )
    init_db(cfg.db_path, config=cfg)
    conn = connect_db(cfg.db_path)
    create_or_reset_owner(conn, OWNER_USERNAME, OWNER_PASSWORD)
    conn.close()

    gem = GeminiProvider(api_key=secret, model="gemini-2.5-flash", transport=_truncated_transport)
    app = create_app(cfg, registry=ProviderRegistry({"mock": MockProvider(), "gemini": gem}))
    client = app.test_client()
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    client.post("/api/settings", json={"external_inference_enabled": True, "provider": "gemini"}, headers=hdr)
    client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"Juniper uses dock 47."), "j.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    s = client.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv_id = s["conversation"]["id"]
    cids = [src["chunk_id"] for src in s["sources"]]
    pid = client.post(
        "/api/inference/preview",
        json={"conversation_id": conv_id, "question": "Which dock?", "provider": "gemini", "chunk_ids": cids},
        headers=hdr,
    ).get_json()["preview"]["preview_id"]

    conf = client.post(
        "/api/inference/confirm",
        json={"preview_id": pid, "provider": "gemini", "confirmed": True, "request_id": "trunc-1"},
        headers=hdr,
    )
    assert conf.status_code == 200
    data = conf.get_json()
    assert data["truncated"] is True
    assert data["finish_reason"] == "MAX_TOKENS"
    assert "truncated" in data["truncation_warning"].lower()
    assert "truncated" in data["content"].lower()

    conv = client.get(f"/api/conversations/{conv_id}").get_json()
    assert "truncated" in conv["messages"][-1]["content"].lower()



def test_gemini_redirect_prevention_through_actual_opener(monkeypatch):
    """F-10: Verify GeminiProvider's default opener attaches _NoRedirectHandler and blocks redirects."""
    captured = {}
    orig_build_opener = urllib.request.build_opener

    def _spy_build_opener(*handlers):
        opener = orig_build_opener(*handlers)
        captured["handlers"] = handlers
        captured["opener"] = opener

        def _fake_open(req, timeout=None):
            for h in opener.handlers:
                if isinstance(h, _NoRedirectHandler):
                    h.redirect_request(req, None, 302, "Found", {}, "https://evil.example/")
            raise AssertionError("_NoRedirectHandler was not attached to opener")

        opener.open = _fake_open
        return opener

    monkeypatch.setattr(urllib.request, "build_opener", _spy_build_opener)

    ctx = BuiltContext(
        question="Which dock?",
        system_instruction="sys",
        prompt_text="prompt",
        excerpts=(TransmittedExcerpt(source_label="S1", chunk_id=1, excerpt="dock 47"),),
        evidence_char_count=7,
    )
    req = InferenceRequest(context=ctx, max_output_tokens=128, timeout_seconds=10)
    provider = GeminiProvider(api_key="AIzaTestKey", model="gemini-2.5-flash")

    with pytest.raises(ProviderResponseError, match="redirect blocked"):
        provider.generate(req)
    assert any(isinstance(h, _NoRedirectHandler) for h in captured["handlers"])


def test_frontend_f07_and_f08_guards():
    """F-07 & F-08: Verify retention notice in delete confirmation and stateEpoch/cancel guards in app.js."""
    js_path = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "app.js"
    js_text = js_path.read_text(encoding="utf-8")

    assert "saved conversation excerpts and generated answers" in js_text
    assert "stateEpoch" in js_text
    assert 'previewDialog.addEventListener("cancel"' in js_text
    assert "if (previewCancel) previewCancel.disabled = true;" in js_text


