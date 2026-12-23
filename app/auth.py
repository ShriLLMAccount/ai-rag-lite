"""Authentication, password hashing, session management, CSRF, and throttling."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable

from flask import abort, current_app, g, jsonify, redirect, request, url_for

from app.database import utc_now_iso

SESSION_COOKIE_NAME = "ai_rag_lite_session"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_MAX_FAILED_ATTEMPTS = 5
_THROTTLE_WINDOW_SECONDS = 300.0
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")
MIN_PASSWORD_LENGTH = 10


@dataclass(frozen=True)
class SessionInfo:
    token_hash: str
    user_id: int
    username: str
    csrf_token: str
    expires_at: str


def hash_password(password: str) -> str:
    """Hash a password using salted scrypt from the Python standard library."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
    except (ValueError, TypeError):
        return False
    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
    except ValueError:
        return False
    return hmac.compare_digest(derived, expected)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def validate_username(username: str) -> str:
    cleaned = username.strip()
    if not _USERNAME_RE.match(cleaned):
        raise ValueError(
            "Username must be 3-64 characters and contain only letters, digits, '.', '_', or '-'."
        )
    return cleaned


def validate_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(password) > 256:
        raise ValueError("Password must be at most 256 characters long.")
    return password


def owner_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM users WHERE id = 1").fetchone()
    return row is not None


def create_or_reset_owner(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    *,
    allow_reset: bool = False,
) -> None:
    """Create the single owner account (or reset if explicitly requested)."""
    cleaned_user = validate_username(username)
    validate_password(password)
    pw_hash = hash_password(password)
    now = utc_now_iso()

    conn.execute("BEGIN IMMEDIATE")
    try:
        exists = owner_exists(conn)
        if exists and not allow_reset:
            raise ValueError("Owner account already exists. Pass --reset to update credentials.")
        if exists:
            conn.execute(
                "UPDATE users SET username = ?, password_hash = ?, updated_at = ? WHERE id = 1",
                (cleaned_user, pw_hash, now),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = 1")
        else:
            conn.execute(
                "INSERT INTO users(id, username, password_hash, created_at, updated_at) VALUES (1, ?, ?, ?, ?)",
                (cleaned_user, pw_hash, now, now),
            )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def is_login_throttled(conn: sqlite3.Connection, remote_addr: str) -> bool:
    """Return True if remote_addr exceeded failed login attempts within the window."""
    cutoff = time.time() - _THROTTLE_WINDOW_SECONDS
    row = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM login_attempts
        WHERE remote_addr = ? AND succeeded = 0 AND attempted_at >= ?
        """,
        (remote_addr, cutoff),
    ).fetchone()
    return bool(row and int(row["cnt"]) >= _MAX_FAILED_ATTEMPTS)


def record_login_attempt(conn: sqlite3.Connection, remote_addr: str, succeeded: bool) -> None:
    now = time.time()
    cutoff = now - (_THROTTLE_WINDOW_SECONDS * 2)
    conn.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (cutoff,))
    if succeeded:
        conn.execute("DELETE FROM login_attempts WHERE remote_addr = ? AND succeeded = 0", (remote_addr,))
    conn.execute(
        "INSERT INTO login_attempts(remote_addr, attempted_at, succeeded) VALUES (?, ?, ?)",
        (remote_addr, now, 1 if succeeded else 0),
    )


def authenticate_user(conn: sqlite3.Connection, username: str, password: str) -> int | None:
    """Verify credentials; return user_id on success or None on failure."""
    row = conn.execute(
        "SELECT id, username, password_hash FROM users WHERE username = ?",
        (username.strip(),),
    ).fetchone()
    if not row:
        # Constant-ish work to avoid trivial user enumeration timing.
        verify_password(password, hash_password("dummy-password-for-timing"))
        return None
    if verify_password(password, str(row["password_hash"])):
        return int(row["id"])
    return None


def cleanup_expired_sessions(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (utc_now_iso(),))


def create_session(conn: sqlite3.Connection, user_id: int, ttl_seconds: int) -> tuple[str, SessionInfo]:
    cleanup_expired_sessions(conn)
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    csrf_token = secrets.token_urlsafe(24)
    now_dt = datetime.now(timezone.utc)
    expires_at = (now_dt + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")

    conn.execute(
        """
        INSERT INTO sessions(token_hash, user_id, csrf_token, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (token_hash, user_id, csrf_token, now_dt.isoformat(timespec="seconds"), expires_at),
    )
    user_row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    username = str(user_row["username"]) if user_row else ""
    return raw_token, SessionInfo(token_hash, user_id, username, csrf_token, expires_at)


def load_session(conn: sqlite3.Connection, raw_token: str | None) -> SessionInfo | None:
    if not raw_token:
        return None
    token_hash = _hash_token(raw_token)
    row = conn.execute(
        """
        SELECT s.token_hash, s.user_id, u.username, s.csrf_token, s.expires_at
        FROM sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = ?
        """,
        (token_hash,),
    ).fetchone()
    if not row:
        return None
    expires_at = str(row["expires_at"])
    if expires_at <= utc_now_iso():
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        return None
    return SessionInfo(
        token_hash=str(row["token_hash"]),
        user_id=int(row["user_id"]),
        username=str(row["username"]),
        csrf_token=str(row["csrf_token"]),
        expires_at=expires_at,
    )


def delete_session(conn: sqlite3.Connection, raw_token: str | None) -> None:
    if not raw_token:
        return
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(raw_token),))


def validate_csrf_token(expected: str | None, provided: str | None) -> bool:
    if not expected or not provided:
        return False
    return provided.isascii() and hmac.compare_digest(expected, provided)


def is_trusted_host(host_header: str, trusted_hosts: tuple[str, ...]) -> bool:
    """Check Host header hostname against trusted host allowlist."""
    if not host_header:
        return False
    raw = host_header.strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        hostname = raw[1:end] if end > 0 else raw
    else:
        hostname = raw.split(":", 1)[0]
    return hostname in trusted_hosts


def redact_secrets(text: str, secrets_to_hide: tuple[str, ...] = ()) -> str:
    """Replace known secret values in error messages or logs."""
    result = text
    for secret in secrets_to_hide:
        if secret and len(secret) >= 6:
            result = result.replace(secret, "[REDACTED]")
    return result


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if g.get("session") is None:
            if request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json":
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("main.login"))
        return view(*args, **kwargs)

    return wrapped


def csrf_required(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        session: SessionInfo | None = g.get("session")
        provided = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if session is None or not validate_csrf_token(session.csrf_token, provided):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Invalid or missing CSRF token."}), 403
            abort(403, description="Invalid or missing CSRF token.")
        return view(*args, **kwargs)

    return wrapped


def set_session_cookie(response: Any, raw_token: str) -> Any:
    cfg = current_app.config["APP_CONFIG"]
    response.set_cookie(
        SESSION_COOKIE_NAME,
        raw_token,
        max_age=cfg.session_ttl_seconds,
        httponly=True,
        samesite="Lax",
        secure=cfg.cookie_secure,
        path="/",
    )
    return response


def clear_session_cookie(response: Any) -> Any:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response
