"""Foreground Waitress entry point. Single instance per data directory."""
import signal
import sqlite3
import sys

from waitress import serve

from app import create_app
from app.config import AppConfig
from app.database import DatabaseError, FTS5UnavailableError
from app.maintenance import exclusive


def terminate(signum, frame):
    raise KeyboardInterrupt


def main() -> int:
    try:
        config = AppConfig.from_env()
        if config.host not in ("localhost", "127.0.0.1", "::1") and not config.cookie_secure:
            print("Warning: non-loopback bind without Secure cookies. Restrict publication to localhost.", file=sys.stderr)
        with exclusive(config.data_dir):
            app = create_app(config)
            signal.signal(signal.SIGTERM, terminate)
            print(f"Waitress listening on {config.host}:{config.port}", flush=True)
            serve(app, host=config.host, port=config.port, threads=4,
                  max_request_body_size=app.config["MAX_CONTENT_LENGTH"],
                  clear_untrusted_proxy_headers=True, ident="ai-rag-lite")
    except KeyboardInterrupt:
        pass
    except (DatabaseError, FTS5UnavailableError, sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        print(f"Startup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
