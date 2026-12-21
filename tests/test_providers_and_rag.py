"""Provider, Gemini mocked HTTP, and RAG privacy/confirmation workflow tests."""

from __future__ import annotations

import io
import json
import socket
import urllib.error
import urllib.request

import pytest

from app.providers.base import (
    InferenceRequest,
    ProviderAuthError,
    ProviderConfigError,
    ProviderNetworkError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from app.providers.gemini import GeminiProvider
from app.providers.mock import MockProvider
from app.services.context_builder import build_rag_context
from app.services.retrieval import RetrievedChunk
from tests.conftest import login_client


class _FakeHTTPResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, size: int = -1) -> bytes:
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _sample_request() -> InferenceRequest:
    chunk = RetrievedChunk(
        source_label="S1",
        document_id=1,
        document_title="secret_filename.txt",
        chunk_id=10,
        chunk_index=0,
        excerpt="The Juniper release uses dock 47.",
        rank_score=-1.5,
    )
    ctx = build_rag_context("Which dock does Juniper use?", [chunk])
    return InferenceRequest(context=ctx, max_output_tokens=256, timeout_seconds=15)


def test_context_excludes_document_filenames_and_paths():
    req = _sample_request()
    assert "secret_filename.txt" not in req.context.prompt_text
    assert "[S1]" in req.context.prompt_text
    assert "dock 47" in req.context.prompt_text


def test_mock_provider_deterministic_citation():
    provider = MockProvider()
    resp = provider.generate(_sample_request())
    assert "dock 47" in resp.text
    assert "[S1]" in resp.text
    assert resp.cited_labels == ("S1",)

    empty_ctx = build_rag_context("Anything?", [])
    empty_resp = provider.generate(InferenceRequest(context=empty_ctx))
    assert "not enough evidence" in empty_resp.text.lower()


def test_gemini_request_construction_and_success():
    captured = {}

    def _fake_transport(req, timeout):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.header_items())
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        payload = {
            "candidates": [
                {"content": {"parts": [{"text": "Juniper uses dock 47 [S1]."}]}}
            ]
        }
        return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

    provider = GeminiProvider(
        api_key="SYNTHETIC_KEY_123456",
        model="gemini-2.5-flash",
        transport=_fake_transport,
    )
    resp = provider.generate(_sample_request())

    assert captured["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    assert "SYNTHETIC_KEY_123456" not in captured["url"]
    assert captured["headers"].get("X-goog-api-key") == "SYNTHETIC_KEY_123456"
    assert captured["timeout"] == 15
    assert "systemInstruction" in captured["body"]
    assert "contents" in captured["body"]
    assert resp.text == "Juniper uses dock 47 [S1]."
    assert resp.cited_labels == ("S1",)


def test_gemini_error_handling():
    # Missing API key
    no_key = GeminiProvider(api_key="", model="gemini-2.5-flash")
    with pytest.raises(ProviderConfigError):
        no_key.generate(_sample_request())

    def _http_err(code):
        def _raiser(*args, **kwargs):
            raise urllib.error.HTTPError("https://example.com", code, "err", {}, None)
        return _raiser

    def _make_provider(transport):
        return GeminiProvider(api_key="SYNTHETIC_KEY_123456", model="gemini-2.5-flash", transport=transport)

    with pytest.raises(ProviderAuthError):
        _make_provider(_http_err(401)).generate(_sample_request())

    with pytest.raises(ProviderRateLimitError):
        _make_provider(_http_err(429)).generate(_sample_request())

    def _timeout(*args, **kwargs):
        raise socket.timeout("timed out")

    with pytest.raises(ProviderTimeoutError):
        _make_provider(_timeout).generate(_sample_request())

    def _net_err(*args, **kwargs):
        raise urllib.error.URLError("connection refused")

    with pytest.raises(ProviderNetworkError):
        _make_provider(_net_err).generate(_sample_request())

    # Malformed JSON
    with pytest.raises(ProviderResponseError):
        _make_provider(lambda *a, **k: _FakeHTTPResponse(b"{bad json")).generate(_sample_request())

    # Empty candidates
    with pytest.raises(ProviderResponseError):
        _make_provider(lambda *a, **k: _FakeHTTPResponse(b'{"candidates": []}')).generate(_sample_request())

    # Empty body
    with pytest.raises(ProviderResponseError):
        _make_provider(lambda *a, **k: _FakeHTTPResponse(b"")).generate(_sample_request())


def test_gemini_blocks_redirects():
    from app.providers.gemini import _NoRedirectHandler

    handler = _NoRedirectHandler()
    req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent")
    with pytest.raises(ProviderResponseError, match="redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/steal")


def test_external_inference_disabled_by_default_even_with_key(app_with_gemini_key):
    client = app_with_gemini_key.test_client()
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    conv_id = client.post("/api/conversations", json={}, headers=hdr).get_json()["conversation"]["id"]
    resp = client.post(
        "/api/inference/preview",
        json={
            "question": "Hello?",
            "conversation_id": conv_id,
            "provider": "gemini",
            "chunk_ids": [],
        },
        headers=hdr,
    )
    assert resp.status_code == 403
    assert "disabled" in resp.get_json()["error"].lower()

    resp2 = client.post(
        "/api/inference/confirm",
        json={
            "question": "Hello?",
            "conversation_id": conv_id,
            "provider": "gemini",
            "chunk_ids": [],
            "confirmed": True,
            "request_id": "req-1",
        },
        headers=hdr,
    )
    assert resp2.status_code == 403


def test_no_inference_without_confirmation_and_duplicate_blocked(client):
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    doc_resp = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"The Juniper release uses dock 47."), "juniper.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert doc_resp.status_code == 201

    search_resp = client.post(
        "/api/search",
        json={"question": "Which dock does Juniper use?"},
        headers=hdr,
    )
    data = search_resp.get_json()
    conv_id = data["conversation"]["id"]
    chunk_ids = [s["chunk_id"] for s in data["sources"]]

    prev = client.post(
        "/api/inference/preview",
        json={
            "question": "Which dock does Juniper use?",
            "conversation_id": conv_id,
            "provider": "mock",
            "chunk_ids": chunk_ids,
        },
        headers=hdr,
    )
    assert prev.status_code == 200
    preview_id = prev.get_json()["preview"]["preview_id"]

    # Unconfirmed call refused
    unconf = client.post(
        "/api/inference/confirm",
        json={
            "preview_id": preview_id,
            "confirmed": False,
            "request_id": "dup-test-1",
        },
        headers=hdr,
    )
    assert unconf.status_code == 400

    # Confirm without preview_id refused
    no_prev = client.post(
        "/api/inference/confirm",
        json={
            "question": "Which dock does Juniper use?",
            "conversation_id": conv_id,
            "provider": "mock",
            "chunk_ids": chunk_ids,
            "confirmed": True,
            "request_id": "dup-test-no-prev",
        },
        headers=hdr,
    )
    assert no_prev.status_code == 400

    # Confirmed call succeeds
    ok = client.post(
        "/api/inference/confirm",
        json={
            "preview_id": preview_id,
            "confirmed": True,
            "request_id": "dup-test-1",
        },
        headers=hdr,
    )
    assert ok.status_code == 200
    assert "[S1]" in ok.get_json()["content"]

    # Reusing the same single-use preview is blocked
    reuse = client.post(
        "/api/inference/confirm",
        json={
            "preview_id": preview_id,
            "confirmed": True,
            "request_id": "dup-test-2",
        },
        headers=hdr,
    )
    assert reuse.status_code == 409

    # Duplicate request_id with a fresh preview is also blocked
    prev2 = client.post(
        "/api/inference/preview",
        json={
            "question": "Which dock does Juniper use?",
            "conversation_id": conv_id,
            "provider": "mock",
            "chunk_ids": chunk_ids,
        },
        headers=hdr,
    ).get_json()["preview"]["preview_id"]
    dup = client.post(
        "/api/inference/confirm",
        json={
            "preview_id": prev2,
            "confirmed": True,
            "request_id": "dup-test-1",
        },
        headers=hdr,
    )
    assert dup.status_code == 409


def test_deleted_sources_never_transmitted(client):
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    doc_resp = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"The Juniper release uses dock 47."), "juniper.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    doc_id = doc_resp.get_json()["document"]["id"]
    search_resp = client.post(
        "/api/search",
        json={"question": "Which dock does Juniper use?"},
        headers=hdr,
    ).get_json()
    conv_id = search_resp["conversation"]["id"]
    chunk_ids = [s["chunk_id"] for s in search_resp["sources"]]

    # Create preview BEFORE deleting the source
    prev_resp = client.post(
        "/api/inference/preview",
        json={
            "question": "Which dock?",
            "conversation_id": conv_id,
            "provider": "mock",
            "chunk_ids": chunk_ids,
        },
        headers=hdr,
    )
    assert prev_resp.status_code == 200
    preview_id = prev_resp.get_json()["preview"]["preview_id"]

    # Delete the source between preview and confirmation
    assert client.delete(f"/api/documents/{doc_id}", headers=hdr).status_code == 200

    # Confirm refuses because the previewed source was deleted
    conf = client.post(
        "/api/inference/confirm",
        json={
            "preview_id": preview_id,
            "confirmed": True,
            "request_id": "deleted-src-test",
        },
        headers=hdr,
    )
    assert conf.status_code == 409

    # Fresh preview also rejects deleted chunk IDs
    prev_after = client.post(
        "/api/inference/preview",
        json={
            "question": "Which dock?",
            "conversation_id": conv_id,
            "provider": "mock",
            "chunk_ids": chunk_ids,
        },
        headers=hdr,
    )
    assert prev_after.status_code == 400
