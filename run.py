"""Entry point for running ai-rag-lite locally with Waitress."""

from __future__ import annotations

import sys

from waitress import serve

from app import create_app
from app.config import AppConfig
from app.database import DatabaseError, FTS5UnavailableError


def main() -> int:
    try:
        config = AppConfig.from_env()
        app = create_app(config)
    except (FTS5UnavailableError, DatabaseError) as exc:
        print(f"Startup error: {exc}", file=sys.stderr)
        return 1

    print(
        f"ai-rag-lite serving locally on http://{config.host}:{config.port} "
        f"(data directory: {config.data_dir})"
    )
    print("Press Ctrl+C to stop.")
    try:
        serve(
            app,
            host=config.host,
            port=config.port,
            threads=4,
            max_request_body_size=app.config["MAX_CONTENT_LENGTH"],
            ident="ai-rag-lite",
        )
    except KeyboardInterrupt:
        print("\nShutting down ai-rag-lite.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
