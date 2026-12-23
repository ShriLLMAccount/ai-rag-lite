"""Export a verified snapshot without sessions or server secrets."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import AppConfig
from app.maintenance import backup, stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="Existing directory or new .sqlite3 file")
    args = parser.parse_args()
    dest = args.destination
    if dest.is_dir():
        dest /= f"ai-rag-lite-{stamp()}.sqlite3"
    if dest.suffix != ".sqlite3":
        parser.error("Use a .sqlite3 filename or existing directory.")
    try:
        print("Verified backup:", backup(AppConfig.from_env().db_path, dest))
    except Exception as exc:
        sys.exit(f"Backup failed: {exc}")


if __name__ == "__main__":
    main()
