"""Local diagnostics. Never print configuration secrets or send provider requests."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import AppConfig
from app.database import SCHEMA_VERSION, verify_fts5_available
from app.maintenance import stage, verify_file
from app.providers.registry import build_default_registry
import shutil
import tempfile


def main():
    cfg = AppConfig.from_env()
    verify_fts5_available()
    print("SQLite", sqlite3.sqlite_version, "FTS5 available")
    print("Free bytes:", shutil.disk_usage(cfg.data_dir).free)
    for status in build_default_registry(cfg).statuses():
        print(status.name, "configured" if status.configured else "unconfigured", "(connectivity untested)")
    with stage(cfg.db_path, tempfile.gettempdir()) as path:
        version = verify_file(path)
    print(f"Schema {version} (app expects {SCHEMA_VERSION}) integrity, foreign keys and FTS index verified")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"Diagnostics failed: {exc}")
