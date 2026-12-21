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

    # 9. Generate mocked answer with valid citation
    ans_resp = client1.post(
        "/api/inference/confirm",
        json={
            "conversation_id": conv_id,
            "question": "Which dock does Juniper use?",
            "provider": "mock",
            "chunk_ids": chunk_ids,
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
