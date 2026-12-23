# Native Linux installation

Use a regular user on Debian, Ubuntu, Linux Mint or WSL2. Choose Python 3.11 or newer with venv, pip, SQLite FTS5 and scrypt. On WSL2 use the Linux filesystem for the project and data. Work from the project root.

```sh
python3 --version
sh scripts/setup.sh
.venv/bin/python scripts/init_owner.py
.venv/bin/python run.py
```

Setup checks the interpreter and SQLite, creates .venv only when absent, installs runtime requirements inside it and probes FTS5 again. It needs package access or a local pip wheel cache. For a different interpreter use `PYTHON=python3.12 sh scripts/setup.sh`. It installs no system packages or services. Repeat setup to satisfy missing requirements. Versions are constrained ranges, not a reproducible byte-for-byte lock. Existing environments are reused. Check that .venv belongs to this project first.

The owner command prompts for a username and hidden password. Run it once. Open http://127.0.0.1:8080 and sign in. In another terminal run `.venv/bin/python scripts/health.py` with the same exported port. The probe reads shell variables only. Stop the foreground process with Ctrl+C. For password recovery, stop the application and use `.venv/bin/python scripts/init_owner.py --reset` on the correct database. This invalidates sessions.

Set AI_RAG_LITE_DATA_DIR consistently before all commands if overriding the default user data directory. Choose a dedicated private directory. The application may set its permissions to 0700. After initializing the owner, export AI_RAG_LITE_REQUIRE_DB=1 to refuse startup on missing data. Run `.venv/bin/python scripts/diagnose.py` for a temporary SQLite snapshot check and local provider status. Use a private temporary filesystem with room for the database. No provider is contacted.

## Troubleshooting and updates

- Missing venv or ensurepip usually means the matching python3-venv package is unavailable. Ask the machine administrator or select another complete interpreter. An FTS5 error requires a Python build linked against SQLite with FTS5.
- For a port conflict export AI_RAG_LITE_PORT=8090 and use the corresponding URL. A rejected host requires a matching bare hostname in AI_RAG_LITE_TRUSTED_HOSTS. Local HTTP needs Secure cookies off.
- For locked or missing storage, confirm the directory, owner permissions, available space and single running process. Never delete WAL files to clear a lock.
- Before upgrading, make a [verified backup](BACKUP_AND_RESTORE.md), stop the process, replace the application code, rerun setup and start with the original data directory. Verify sign-in and search. Retain the old version and snapshot until checks pass.
- To uninstall, stop the server, retain private data and a separate verified backup, then remove only the application checkout and its dedicated virtual environment. Preserve separately managed secrets. There is no system service to uninstall.
