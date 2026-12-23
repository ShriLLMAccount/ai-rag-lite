"""Flask application factory for ai-rag-lite."""

from __future__ import annotations

import logging
import threading
import sqlite3
from collections import deque

from flask import Flask, abort, g, jsonify, request

from app.auth import SESSION_COOKIE_NAME, is_trusted_host, load_session
from app.config import AppConfig
from app.storage import check_startup
from app.database import connect_db, get_all_preferences, init_db
from app.providers.registry import ProviderRegistry, build_default_registry
from app.services.preview_store import PreviewStore


def create_app(
    config: AppConfig | None = None,
    *,
    registry: ProviderRegistry | None = None,
) -> Flask:
    """Create and configure the Flask application instance."""
    app_config = config or AppConfig.from_env()
    check_startup(app_config)
    init_db(app_config.db_path, config=app_config, existing=app_config.require_db)

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["SECRET_KEY"] = app_config.secret_key
    app.config["APP_CONFIG"] = app_config
    # Slightly above 1 MiB to allow multipart form overhead while enforcing 1 MiB per file.
    app.config["MAX_CONTENT_LENGTH"] = app_config.max_upload_bytes + 64 * 1024
    app.config["TESTING"] = app_config.testing

    app.extensions["provider_registry"] = registry or build_default_registry(app_config)
    app.extensions["inference_lock"] = threading.Lock()
    app.extensions["preview_store"] = PreviewStore()
    app.extensions["recent_request_ids"] = deque(maxlen=256)
    app.extensions["recent_request_ids_lock"] = threading.Lock()

    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    @app.before_request
    def _before_request() -> None:
        if not app_config.testing and not is_trusted_host(request.host, app_config.trusted_hosts):
            abort(400, description="Untrusted Host header.")
        elif app_config.testing and request.host:
            # Allow Flask test client's default "localhost" host while still testing invalid hosts.
            if not is_trusted_host(request.host, app_config.trusted_hosts):
                abort(400, description="Untrusted Host header.")

        if request.endpoint == "main.health":
            return
        if app_config.require_db and not app_config.db_path.is_file():
            return jsonify(error="Persistent storage unavailable."), 503
        conn = (connect_db(app_config.db_path, existing=True) if app_config.require_db
                else connect_db(app_config.db_path))
        g.db = conn
        raw_token = request.cookies.get(SESSION_COOKIE_NAME)
        g.session = load_session(conn, raw_token)
        g.preferences = get_all_preferences(conn) if g.session is not None else {"theme": "light"}

    @app.teardown_request
    def _teardown_request(_exc: BaseException | None) -> None:
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'self'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        if not request.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.errorhandler(sqlite3.Error)
    def _database_error(exc):
        if (getattr(exc, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return jsonify(error="Database busy. Please retry shortly."), 503, {"Retry-After": "1"}
        if getattr(exc, "sqlite_errorcode", 0) & 255 == sqlite3.SQLITE_FULL:
            return jsonify(error="Storage full. Free space and retry."), 507
        return jsonify(error="Database operation failed."), 500

    @app.errorhandler(400)
    def _invalid_input(exc):
        return jsonify(error="Invalid request. Check the text and numeric values."), 400

    @app.errorhandler(413)
    def _payload_too_large(_err):
        max_kib = app_config.max_upload_bytes // 1024
        return jsonify({"error": f"Upload exceeds the maximum allowed size of {max_kib} KiB."}), 413

    @app.errorhandler(404)
    def _not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Resource not found."}), 404
        return "Not found.", 404

    @app.errorhandler(500)
    def _internal_error(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "An internal server error occurred."}), 500
        return "An internal server error occurred.", 500

    from app.routes import main_bp

    app.register_blueprint(main_bp)
    return app
