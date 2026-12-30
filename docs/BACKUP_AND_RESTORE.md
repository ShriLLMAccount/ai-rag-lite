# Portable backups and offline restore

Snapshots contain plaintext documents, excerpts, conversations, preferences, owner password hashes and login records. Keep them private and use protected storage. A snapshot excludes session rows, the separate secret_key file, environment configuration and provider credentials. User-authored content can itself contain sensitive information. This is neither encryption nor forensic sanitization.

## Export

From the checkout with the usual data directory configured, choose an existing private directory on a filesystem supporting hard links, or a new .sqlite3 filename.

```sh
mkdir -p -m 700 "$HOME/lite-backups"
.venv/bin/python scripts/backup.py "$HOME/lite-backups"
```

The application may be running. The SQLite online backup API includes committed WAL data. A private staged snapshot is checked for schema, integrity, foreign keys and FTS consistency, stripped of sessions and checked again. snapshot_info records the application version, schema and UTC timestamp. Publication refuses existing files. Copy the finished standalone snapshot to another protected device. Never copy a running database or its sidecars by hand.

## Restore on this or another computer

1. Install the application with a compatible schema (`v2`, which also accepts legacy `v1` backups). Stop Waitress and all other writers. Check the target AI_RAG_LITE_DATA_DIR before continuing. On a fresh machine skip owner initialization.
2. Use only a trusted backup. Set SNAPSHOT to the transferred file. For a fresh destination run the first command below. Only use the second command when deliberately replacing existing data.

```sh
.venv/bin/python scripts/restore.py "$SNAPSHOT"
.venv/bin/python scripts/restore.py "$SNAPSHOT" --replace
```

Legacy schema `v1` portable backups are automatically validated against the v1 schema reference, migrated transactionally to schema `v2` inside the staged copy, and re-validated before replacing the target database. Virtual folders and saved conversation retrieval scopes (`scope_mode`, `scope_document_ids`) are preserved in v2 backups and restores.

## Migration Rollback vs. Application-Version Downgrade

- **Automatic transactional migration rollback**: If upgrading a schema `v1` database to `v2` is interrupted or raises an error inside `init_db()`, SQLite rolls back the `BEGIN IMMEDIATE` transaction so the database remains untouched at schema `v1`.
- **Application-version downgrade (returning from `v2` to `v1`)**: The older `v1` `scripts/restore.py` utility rejects in-place replacement of a `v2` database with `"Unsupported schema version."` To safely downgrade to `e154219`:
  1. Stop the `v2` application and **preserve the original `v2` database and volume untouched**.
  2. Never delete the original database or manually modify `schema_migrations`.
  3. Create a **fresh, protected data directory** (`chmod 700`) and point the `v1` application at it via `AI_RAG_LITE_DATA_DIR`.
  4. Restore your verified pre-upgrade `v1` backup into that fresh directory using the `v1` `scripts/restore.py "$V1_SNAPSHOT"`.
  5. Verify with `scripts/diagnose.py` before resuming service.

3. Run `.venv/bin/python scripts/diagnose.py`, restart and log in with the backed-up owner. Check searches, history, storage and provider preferences. An external opt-in saved in preferences survives restoration. Leave provider credentials unset until reviewed. See [installation](INSTALLATION.md) for password recovery.

Restore validates a staged copy, removes export metadata and sessions, checkpoints the old database through SQLite and refuses unexpected sidecars. Existing data gets a separate recovery snapshot beside the database before atomic replacement. A private link to the original supports rollback on post-install verification failure. Use the recovery snapshot with the same restore command if further recovery is needed. Retain space for the original, incoming stage, recovery copy and SQLite journals. Insufficient room or a damaged existing database can prevent replacement. Preserve the old directory and restore into a new empty directory in that case.

The instance lock is cooperative. Run the supported run.py entry point and stop independent SQLite tools and alternate servers yourself. Use a local filesystem with reliable locking, hard links and atomic rename. A sudden power loss or filesystem failure still requires an independent backup.

The application generates a new local secret when absent or uses AI_RAG_LITE_SECRET_KEY supplied separately. Preserve any explicitly managed secret in a secret manager. It is not a database decryption key. Restored sessions cannot be reused.
