"""Shared pytest fixtures and network-blocking guard."""

from __future__ import annotations

import socket
import urllib.request
from pathlib import Path

import pytest

from app import create_app
from app.auth import create_or_reset_owner
from app.config import AppConfig
from app.database import connect_db, init_db
from app.providers.gemini import GeminiProvider
from app.providers.mock import MockProvider
from app.providers.registry import ProviderRegistry

OWNER_USERNAME = "owner"
OWNER_PASSWORD = "TestPassword!2026"


@pytest.fixture(autouse=True)
def _block_external_network(monkeypatch):
    """Fail immediately if any test attempts an unexpected real network request."""

    def _blocked_urlopen(*args, **kwargs):
        raise AssertionError(f"Blocked unexpected urllib request during test: {args[:1]}")

    def _blocked_connect(self, address):
        raise AssertionError(f"Blocked unexpected socket connect during test: {address!r}")

    monkeypatch.setattr(urllib.request, "urlopen", _blocked_urlopen)
    monkeypatch.setattr(socket.socket, "connect", _blocked_connect)


@pytest.fixture()
def app_config(tmp_path: Path) -> AppConfig:
    data_dir = tmp_path / "data"
    return AppConfig.from_env(
        data_dir=data_dir,
        secret_key="test-secret-key-" + "a" * 32,
        load_dotenv=False,
        testing=True,
    )


@pytest.fixture()
def app(app_config: AppConfig):
    init_db(app_config.db_path)
    conn = connect_db(app_config.db_path)
    create_or_reset_owner(conn, OWNER_USERNAME, OWNER_PASSWORD)
    conn.close()
    return create_app(app_config)


@pytest.fixture()
def app_with_gemini_key(tmp_path: Path):
    cfg = AppConfig(
        data_dir=tmp_path / "gem_data",
        db_path=tmp_path / "gem_data" / "ai_rag_lite.sqlite3",
        secret_key="test-secret-key-" + "b" * 32,
        gemini_api_key="AIzaSyntheticTestKeyNotReal123456",
        gemini_model="gemini-2.5-flash",
        testing=True,
    )
    init_db(cfg.db_path)
    conn = connect_db(cfg.db_path)
    create_or_reset_owner(conn, OWNER_USERNAME, OWNER_PASSWORD)
    conn.close()
    registry = ProviderRegistry(
        {
            "mock": MockProvider(),
            "gemini": GeminiProvider(
                api_key=cfg.gemini_api_key,
                model=cfg.gemini_model,
                max_response_bytes=cfg.max_provider_response_bytes,
            ),
        }
    )
    return create_app(cfg, registry=registry)


@pytest.fixture()
def client(app):
    return app.test_client()


def login_client(client, username: str = OWNER_USERNAME, password: str = OWNER_PASSWORD) -> str:
    """Log in via POST /login and return the session CSRF token."""
    resp = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    marker = '<meta name="csrf-token" content="'
    idx = html.find(marker)
    assert idx != -1, "CSRF meta tag missing after login"
    start = idx + len(marker)
    end = html.find('"', start)
    return html[start:end]
