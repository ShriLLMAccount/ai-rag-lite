#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python_bin=${PYTHON:-python3}
"$python_bin" - <<'PY'
import hashlib, sqlite3, sys, venv
if not hasattr(hashlib, 'scrypt'):
    sys.exit('Python with scrypt support required')
if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer required")
sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
print("Python and SQLite FTS5 available:", sys.version.split()[0], sqlite3.sqlite_version)
PY
if [ ! -e .venv ]; then
    "$python_bin" -m venv .venv
fi
.venv/bin/python -c 'import sys; sys.exit(0 if sys.prefix != sys.base_prefix and sys.version_info >= (3,11) else "Invalid virtual environment")'
.venv/bin/python -m pip --require-virtualenv install -r requirements.txt
.venv/bin/python -c 'from app.database import verify_fts5_available; verify_fts5_available()'
echo "Ready. Run .venv/bin/python scripts/init_owner.py once, then .venv/bin/python run.py"
