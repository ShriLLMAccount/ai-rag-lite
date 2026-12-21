"""Security checks and complete 15-step functional acceptance test."""

from __future__ import annotations

import io

from app import create_app
from app.auth import create_or_reset_owner, redact_secrets
from app.database import connect_db, init_db
from tests.conftest import OWNER_PASSWORD, OWNER_USERNAME, login_client


def test_secret_redaction():
    secret = "AIzaVerySecretSyntheticKey999"
    cleaned = redact_secrets(f"Request failed with {secret} in header", (secret,))
    assert secret not in cleaned
    assert "[REDACTED]" in cleaned


def test_untrusted_html_is_escaped_and_security_headers_present(client):
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    xss_payload = b"<script>alert('xss')</script> Juniper dock 47."
    up = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(xss_payload), "<img src=x onerror=alert(1)>.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert up.status_code == 201

    client.post("/api/search", json={"question": "<b>Juniper</b>"}, headers=hdr)
    page = client.get("/")
    html = page.get_data(as_text=True)

    assert "<script>alert('xss')</script>" not in html
    assert "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;" in html
    assert "<b>Juniper</b>" not in html
    assert page.headers["X-Content-Type-Options"] == "nosniff"
    assert page.headers["X-Frame-Options"] == "DENY"
    assert page.headers["Referrer-Policy"] == "no-referrer"
    assert "Content-Security-Policy" in page.headers


def test_full_functional_acceptance_workflow(app_config):
    # 1. Initialize fresh database
    init_db(app_config.db_path)

    # 2. Create owner account
    conn = connect_db(app_config.db_path)
    create_or_reset_owner(conn, OWNER_USERNAME, OWNER_PASSWORD)
    conn.close()

    app1 = create_app(app_config)
    client1 = app1.test_client()

    # 3. Log in
    csrf = login_client(client1)
    hdr = {"X-CSRF-Token": csrf}

    # 4. Create a conversation
    conv_resp = client1.post("/api/conversations", json={"title": "Acceptance Chat"}, headers=hdr)
    assert conv_resp.status_code == 201
    conv_id = conv_resp.get_json()["conversation"]["id"]

    # 5. Upload Juniper document
    juniper_resp = client1.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"The Juniper release uses dock 47."), "juniper.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert juniper_resp.status_code == 201
    juniper_id = juniper_resp.get_json()["document"]["id"]

    # 6. Upload second unrelated document
    other_resp = client1.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"Annual office picnic menu includes lemonade."), "picnic.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert other_resp.status_code == 201

    # 7. Ask "Which dock does Juniper use?"
    search_resp = client1.post(
        "/api/search",
        json={"conversation_id": conv_id, "question": "Which dock does Juniper use?"},
        headers=hdr,
    )
    assert search_resp.status_code == 200
    sdata = search_resp.get_json()

    # 8. Verify correct source excerpt retrieved
    assert len(sdata["sources"]) >= 1
    assert "dock 47" in sdata["sources"][0]["excerpt"]
    chunk_ids = [s["chunk_id"] for s in sdata["sources"]]

    # 9. Preview and generate mocked answer with valid citation
    prev_resp = client1.post(
        "/api/inference/preview",
        json={
            "conversation_id": conv_id,
            "question": "Which dock does Juniper use?",
            "provider": "mock",
            "chunk_ids": chunk_ids,
        },
        headers=hdr,
    )
    assert prev_resp.status_code == 200
    preview_id = prev_resp.get_json()["preview"]["preview_id"]

    ans_resp = client1.post(
        "/api/inference/confirm",
        json={
            "preview_id": preview_id,
            "confirmed": True,
            "request_id": "accept-1",
        },
        headers=hdr,
    )
    assert ans_resp.status_code == 200
    adata = ans_resp.get_json()
    assert "dock 47" in adata["content"]
    assert "[S1]" in adata["content"]

    # 10. Restart the application
    app2 = create_app(app_config)
    client2 = app2.test_client()
    csrf2 = login_client(client2)
    hdr2 = {"X-CSRF-Token": csrf2}

    # 11. Verify conversation and document persistence
    docs_after = client2.get("/api/documents").get_json()["documents"]
    assert len(docs_after) == 2
    conv_after = client2.get(f"/api/conversations/{conv_id}").get_json()
    assert len(conv_after["messages"]) == 3  # question, offline_search, ai_answer
    assert "dock 47" in conv_after["messages"][2]["content"]

    # 12. Delete the Juniper document
    del_resp = client2.delete(f"/api/documents/{juniper_id}", headers=hdr2)
    assert del_resp.status_code == 200

    # 13. Verify fresh Juniper search no longer retrieves it
    fresh_search = client2.post(
        "/api/search",
        json={"conversation_id": conv_id, "question": "Which dock does Juniper use?"},
        headers=hdr2,
    ).get_json()
    assert fresh_search["sources"] == []

    # 14. Log out
    out = client2.post("/logout", data={"csrf_token": csrf2}, follow_redirects=False)
    assert out.status_code == 302

    # 15. Verify private resources are inaccessible
    assert client2.get("/api/documents").status_code == 401
    assert client2.get(f"/api/conversations/{conv_id}").status_code == 401
    assert client2.get("/").status_code == 302


def test_preview_evidence_tampering_and_isolation(client):
    from app.database import connect_db

    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    doc_resp = client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"The Juniper release uses dock 47."), "juniper.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    assert doc_resp.status_code == 201
    search = client.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv_id = search["conversation"]["id"]
    chunk_ids = [s["chunk_id"] for s in search["sources"]]

    # Session isolation: claim with wrong token hash fails with 403
    prev = client.post(
        "/api/inference/preview",
        json={"conversation_id": conv_id, "question": "Which dock?", "provider": "mock", "chunk_ids": chunk_ids},
        headers=hdr,
    ).get_json()["preview"]
    store = client.application.extensions["preview_store"]
    rec, status, _ = store.claim(prev["preview_id"], "different-session-hash")
    assert rec is None
    assert status == 403

    # Expiration: create an already-expired preview record
    expired = store.create(
        token_hash="any-hash",
        user_id=1,
        conversation_id=conv_id,
        provider="mock",
        model="mock-v1",
        is_external=False,
        question="Expired?",
        chunk_ids=tuple(chunk_ids),
        document_ids=(doc_resp.get_json()["document"]["id"],),
        source_labels=("S1",),
        evidence_texts=("The Juniper release uses dock 47.",),
        system_instruction="sys",
        max_output_tokens=128,
        ttl_seconds=-1.0,
    )
    rec2, status2, _ = store.claim(expired.preview_id, "any-hash")
    assert rec2 is None
    assert status2 == 410

    # Evidence modified between preview and confirm fails with 409
    db_path = client.application.config["APP_CONFIG"].db_path
    conn = connect_db(db_path)
    try:
        conn.execute("UPDATE document_chunks SET content = ? WHERE id = ?", ("TAMPERED TEXT", chunk_ids[0]))
        conn.commit()
    finally:
        conn.close()

    conf = client.post(
        "/api/inference/confirm",
        json={"preview_id": prev["preview_id"], "confirmed": True, "request_id": "tamper-1"},
        headers=hdr,
    )
    assert conf.status_code == 409
    assert "changed" in conf.get_json()["error"].lower()


def test_atomic_settings_and_strict_boolean_validation(client):
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    # Non-boolean external_inference_enabled must be rejected
    bad_bool = client.post(
        "/api/settings",
        json={"external_inference_enabled": "true", "theme": "dark"},
        headers=hdr,
    )
    assert bad_bool.status_code == 400

    # Mixed payload with an invalid field must not partially apply valid fields
    bad_mixed = client.post(
        "/api/settings",
        json={"external_inference_enabled": True, "top_k": 9999},
        headers=hdr,
    )
    assert bad_mixed.status_code == 400
    prefs = client.post("/api/settings", json={}, headers=hdr).get_json()["preferences"]
    assert prefs["external_inference_enabled"] == "0"

    # Valid boolean update succeeds atomically
    ok = client.post(
        "/api/settings",
        json={"external_inference_enabled": True, "top_k": 3},
        headers=hdr,
    )
    assert ok.status_code == 200
    prefs_after = ok.get_json()["preferences"]
    assert prefs_after["external_inference_enabled"] == "1"
    assert prefs_after["top_k"] == "3"


def test_unsupported_citation_detection_persists_warning(client):
    from app.providers.base import InferenceProvider, InferenceResponse, ProviderStatus

    class _HallucinatingCitationProvider(InferenceProvider):
        name = "mock"
        display_name = "Hallucinating Mock"
        is_external = False

        def status(self) -> ProviderStatus:
            return ProviderStatus(
                name="mock",
                display_name="Hallucinating Mock",
                is_external=False,
                configured=True,
                model="mock-hallucinate",
                note="Test provider",
            )

        def generate(self, request) -> InferenceResponse:
            return InferenceResponse(
                text="Answer citing valid [S1] and fabricated [S99].",
                provider="mock",
                model="mock-hallucinate",
                cited_labels=("S1", "S99"),
            )

    client.application.extensions["provider_registry"]._providers["mock"] = _HallucinatingCitationProvider()
    csrf = login_client(client)
    hdr = {"X-CSRF-Token": csrf}

    client.post(
        "/api/documents",
        data={"file": (io.BytesIO(b"The Juniper release uses dock 47."), "juniper.txt")},
        headers=hdr,
        content_type="multipart/form-data",
    )
    search = client.post("/api/search", json={"question": "Which dock?"}, headers=hdr).get_json()
    conv_id = search["conversation"]["id"]
    chunk_ids = [s["chunk_id"] for s in search["sources"]]

    prev_id = client.post(
        "/api/inference/preview",
        json={"conversation_id": conv_id, "question": "Which dock?", "provider": "mock", "chunk_ids": chunk_ids},
        headers=hdr,
    ).get_json()["preview"]["preview_id"]

    ans = client.post(
        "/api/inference/confirm",
        json={"preview_id": prev_id, "confirmed": True, "request_id": "cite-warn-1"},
        headers=hdr,
    )
    assert ans.status_code == 200
    data = ans.get_json()
    assert data["cited_labels"] == ["S1"]
    assert data["unsupported_citations"] == ["S99"]
    assert "citation_warning" in data
    assert "[S99]" in data["citation_warning"]

    # Warning persists in stored conversation history
    conv = client.get(f"/api/conversations/{conv_id}").get_json()
    assert "unsupported citation" in conv["messages"][-1]["content"].lower()

