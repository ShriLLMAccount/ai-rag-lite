"""Restore a trusted ai-rag-lite snapshot while the server is stopped."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import AppConfig
from app.maintenance import restore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--replace", action="store_true", help="Confirm replacement of the existing database")
    args = parser.parse_args()
    try:
        recovery = restore(args.snapshot, AppConfig.from_env().db_path, replace=args.replace)
        if recovery:
            print("Recovery snapshot:", recovery)
        print("Restored and verified. Sign in again.")
    except Exception as exc:
        sys.exit(f"Restore failed: {exc}")


if __name__ == "__main__":
    main()
