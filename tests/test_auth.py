"""Authentication, session, CSRF, throttling, and host-validation tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import create_app
from app.auth import (
    SESSION_COOKIE_NAME,
    create_or_reset_owner,
    hash_password,
    verify_password,
)
from app.database import connect_db, init_db
from tests.conftest import OWNER_PASSWORD, OWNER_USERNAME, login_client


def test_password_hashing_and_verification():
    pw = "StrongSyntheticPass!99"
    h1 = hash_password(pw)
    h2 = hash_password(pw)
    assert h1 != h2  # unique random salt
    assert h1.startswith("scrypt$")
    assert verify_password(pw, h1) is True
    assert verify_password("WrongPassword!", h1) is False
    assert verify_password(pw, "invalid-hash") is False


def test_owner_initialization_refuses_duplicate_without_reset(app_config):
    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    try:
        create_or_reset_owner(conn, "alice", "ValidPass!12345")
        with pytest.raises(ValueError, match="already exists"):
            create_or_reset_owner(conn, "alice", "OtherPass!12345")
        create_or_reset_owner(conn, "alice", "ResetPass!12345", allow_reset=True)
    finally:
        conn.close()


def test_private_routes_require_authentication(client):
    assert client.get("/").status_code == 302
    assert "/login" in client.get("/").headers["Location"]
    assert client.get("/settings").status_code == 302
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/conversations").status_code == 401
    assert client.post("/api/search", json={"question": "test"}).status_code == 401


def test_login_logout_and_session_invalidation(client):
    # Wrong password
    bad = client.post("/login", data={"username": OWNER_USERNAME, "password": "wrong"})
    assert bad.status_code == 401
    assert "Invalid username or password" in bad.get_data(as_text=True)

    # Correct password
    csrf = login_client(client)
    assert csrf
    assert client.get("/").status_code == 200
    assert client.get("/api/documents").status_code == 200

    # Logout with CSRF
    out = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert out.status_code == 302
    assert "/login" in out.headers["Location"]

    # Private routes inaccessible again
    assert client.get("/api/documents").status_code == 401
    assert client.get("/").status_code == 302


def test_csrf_protection_on_mutating_routes(client):
    csrf = login_client(client)
    # Missing CSRF rejected
    resp = client.post("/api/conversations", json={"title": "No CSRF"})
    assert resp.status_code == 403
    # Wrong CSRF rejected
    resp = client.post(
        "/api/conversations",
        json={"title": "Bad CSRF"},
        headers={"X-CSRF-Token": "wrong-token"},
    )
    assert resp.status_code == 403
    # Valid CSRF accepted
    resp = client.post(
        "/api/conversations",
        json={"title": "Good CSRF"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 201


def test_expired_session_rejected(app, app_config):
    client = app.test_client()
    login_client(client)
    assert client.get("/api/documents").status_code == 200

    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
    conn = connect_db(app_config.db_path)
    try:
        conn.execute("UPDATE sessions SET expires_at = ?", (past,))
    finally:
        conn.close()

    assert client.get("/api/documents").status_code == 401


def test_login_throttling(client):
    for _ in range(5):
        resp = client.post("/login", data={"username": OWNER_USERNAME, "password": "wrong"})
        assert resp.status_code == 401
    throttled = client.post("/login", data={"username": OWNER_USERNAME, "password": OWNER_PASSWORD})
    assert throttled.status_code == 429


def test_untrusted_host_rejected(client):
    resp = client.get("/health", headers={"Host": "evil.example.com"})
    assert resp.status_code == 400


def test_cookie_attributes(client):
    resp = client.post("/login", data={"username": OWNER_USERNAME, "password": OWNER_PASSWORD})
    set_cookie = resp.headers.get("Set-Cookie", "")
    assert SESSION_COOKIE_NAME in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=Lax" in set_cookie


def test_login_without_owner_shows_guidance(app_config):
    init_db(app_config.db_path)
    fresh_app = create_app(app_config)
    resp = fresh_app.test_client().get("/login")
    assert resp.status_code == 200
    assert "init_owner.py" in resp.get_data(as_text=True)
