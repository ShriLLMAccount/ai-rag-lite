"""CLI tool to initialize or reset the single owner account with hidden password entry."""

from __future__ import annotations

import argparse
import getpass
import sys
import sqlite3
from pathlib import Path

# Allow running directly as `python scripts/init_owner.py` from repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.auth import create_or_reset_owner, owner_exists, validate_password, validate_username
from app.config import AppConfig
from app.maintenance import exclusive
from app.database import DatabaseError, FTS5UnavailableError, connect_db, init_db


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize the ai-rag-lite owner account.")
    parser.add_argument("--username", help="Owner username (3-64 chars: letters, digits, ., _, -)")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Update the existing owner account and invalidate active sessions.",
    )
    args = parser.parse_args()

    try:
        config = AppConfig.from_env()
        with exclusive(config.data_dir):
            init_db(config.db_path, config=config, existing=args.reset)
            return configure(config, args)
    except (FTS5UnavailableError, DatabaseError, sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def configure(config, args):
    conn = connect_db(config.db_path)
    try:
        if owner_exists(conn) and not args.reset:
            print(
                "Owner account already exists. Use --reset to update credentials.",
                file=sys.stderr,
            )
            return 1

        username = args.username or input("Owner username: ").strip()
        try:
            username = validate_username(username)
        except ValueError as exc:
            print(f"Invalid username: {exc}", file=sys.stderr)
            return 1

        password = getpass.getpass("Owner password (hidden, min 10 chars): ")
        confirm = getpass.getpass("Confirm password (hidden): ")
        if password != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            return 1
        try:
            validate_password(password)
        except ValueError as exc:
            print(f"Invalid password: {exc}", file=sys.stderr)
            return 1

        create_or_reset_owner(conn, username, password, allow_reset=args.reset)
        action = "updated" if args.reset else "created"
        print(f"Owner account '{username}' {action} in {config.db_path}.")
        return 0
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
