# Batch 8 Report — Hierarchical Document Management & Multi-Document Retrieval

**Date**: 2026-12-30  
**Baseline commit**: `e154219` (`feature/folders-multi-document`)  
**Status**: Implemented and verified locally (uncommitted for independent review)

---

## 1. Schema Changes & Migration (v1 → v2)

`SCHEMA_VERSION` is bumped from `1` to `2` in `app/database.py`.

### Added DDL
- **`folders` table**:
  - `id INTEGER PRIMARY KEY AUTOINCREMENT`
  - `name TEXT NOT NULL`
  - `parent_id INTEGER REFERENCES folders(id) ON DELETE RESTRICT`
  - `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`
  - Indexes: `idx_folders_parent_id(parent_id, name)` and unique `idx_folders_parent_name(COALESCE(parent_id, 0), name COLLATE NOCASE)`.
- **`documents.folder_id`**:
  - `INTEGER REFERENCES folders(id) ON DELETE SET NULL` (default `NULL` = unfiled at root).
  - Index: `idx_documents_folder_id(folder_id)`.
- **`conversations.scope_mode` & `conversations.scope_document_ids`**:
  - `scope_mode TEXT NOT NULL DEFAULT 'all' CHECK (scope_mode IN ('all', 'selected'))`.
  - `scope_document_ids TEXT` (JSON array of sorted unique integer document IDs when `scope_mode='selected'`, else `NULL`).

### Migration & Rollback Behavior
- Runs inside `BEGIN IMMEDIATE` ... `COMMIT` in `app/database.py:init_db()`.
- On any exception, `ROLLBACK` restores the database cleanly to v1 (verified by `test_migration_rollback_on_injected_failure`).
- Existing documents, IDs, SHA-256 hashes, chunks, FTS5 entries, conversations, and historical `message_sources` citations are preserved unchanged.
- Forward schema versions (`> SCHEMA_VERSION`) raise `DatabaseError` rather than being overwritten.
- `app/storage.py:check_startup()` accepts schema `1..SCHEMA_VERSION` so an existing v1 Railway volume passes the startup guard (`AI_RAG_LITE_REQUIRE_DB=1`) and migrates cleanly on boot.
- `app/maintenance.py:restore()` validates legacy v1 portable backups against `_SCHEMA_V1_STATEMENTS`, migrates them transactionally to v2 inside the staged copy, drops `snapshot_info`, clears `sessions`, re-validates integrity/FK/FTS, and atomically replaces the target.

---

## 2. Virtual Folders & Selection Semantics

- Implemented in `app/services/folders.py`.
- **No physical filesystem directories**: all hierarchy is stored in SQLite.
- **Name validation**: trims whitespace, rejects empty, control chars, NUL, `/`, `\`, `.`, `..`, and names > 80 characters. Sibling uniqueness enforced case-insensitively.
- **Cycle & depth safety**: prevents self-parenting, moving into descendants, and nesting beyond `MAX_FOLDER_DEPTH = 16` or `MAX_FOLDERS = 1000`.
- **Non-destructive folder deletion**: deleting a folder moves contained documents and child subfolders to its parent (or root) inside a single transaction. If a promoted child subfolder collides by name with an existing sibling in the parent, deletion aborts cleanly with HTTP `409`.
- **Zero re-indexing moves**: moving single or multiple documents updates only `documents.folder_id`. Document IDs, hashes, chunks, and `chunks_fts` are untouched.
- **Stable scope snapshots**:
  - Unrestricted `All documents` (`scope_mode='all'`) searches the full library.
  - Restricted selection (`scope_mode='selected'`, `document_ids=[...]`) persists a fixed snapshot of IDs. Newly uploaded or moved-in documents do NOT silently enter the restricted scope.
  - Empty selection (`scope_mode='selected'`, `document_ids=[]`) disables Search and Generate and never broadens to `'all'`.
  - Deleted documents in a restricted snapshot remain tracked (`missing_count`) and never broaden the conversation to `'all'`.

---

## 3. API Changes

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `/api/folders` | `GET` | Flat folder metadata with direct/recursive document counts and child folder counts (2 queries, no content loaded) |
| `/api/folders` | `POST` | Create folder/subfolder (`{name, parent_id?}`) |
| `/api/folders/<id>` | `PATCH` | Rename and/or move folder (`{name?, parent_id?}`) |
| `/api/folders/<id>` | `DELETE` | Delete virtual folder, preserving documents and child subfolders |
| `/api/folders/<id>/document-ids` | `GET` | Return document IDs inside folder (`?recursive=1` default) |
| `/api/documents/all-ids` | `GET` | Lightweight list of `{id, title, folder_id}` for retrieval selector |
| `/api/documents/move` | `POST` | Bulk move documents (`{document_ids, folder_id}`) |
| `/api/documents/<id>` | `PATCH` | Single document move (`{folder_id}`) |
| `/api/documents` | `POST` | Accepts optional `folder_id` form field to upload directly into folder |
| `/api/documents` | `GET` | Accepts optional `folder_id` (int or `root`) |
| `/api/conversations/<id>/scope` | `GET`/`PUT` | Read or persist conversation retrieval scope snapshot |
| `/api/search` | `POST` | Accepts `scope_mode` and `document_ids` (legacy `document_id` still supported); returns scope counts |
| `/api/inference/preview` | `POST` | Validates chunk membership against active scope; returns `selected_document_count` and `contributing_document_count` |
| `/api/inference/confirm` | `POST` | Enforces preview's saved scope snapshot alongside content/document verification |

---

## 4. Verification Results

- **Pytest**: `87 passed, 2 skipped` (Python 3.14.4). Skipped tests are the two Node.js JS harnesses (`node` not installed locally). `tests/workspace.js` has been updated for the hierarchical multi-document selector, virtual folders, indeterminate checkboxes, empty-selection disabling, follow-up eligibility, and document-management independence.
- **Retrieval Evaluation (`scripts/evaluate.py`)**:
  - `document` / `evidence`: Recall@1 `0.9135`, Recall@3 `0.9615`, Recall@4 `0.9615`, MRR@4 `0.9615`
  - Negative hits: `5 / 10`, mean `0.282 ms`, p95 `1.112 ms`
- **Standard Benchmark (`scripts/benchmark.py`, 20 × 50 KiB docs, 30 queries)**:
  - Startup: `93.1 ms`
  - Ingestion: `2.47 ms/doc`
  - Retrieval avg: `2.646 ms` (p95 `3.054 ms`)
  - Mock inference avg: `0.708 ms`
  - Idle RSS: `39.0 MiB` (`40,882,176` B)
  - Current RSS: `43.3 MiB` (`45,408,256` B)
  - Peak RSS (`VmHWM`): **`54.4 MiB`** (`57,036,800` B — exact parity with ~54 MiB historical baseline! Previous `152.8 MiB` reading was caused by `resource.getrusage().ru_maxrss` inheriting the parent runner's high-water mark before `exec()`; bare Python `VmHWM` is `11.56 MiB` vs `ru_maxrss` `152.57 MiB`.)
  - Separated stage profiling: `create_app` `38.73 MiB`, after `scrypt` owner creation `54.53 MiB` (`VmRSS` `38.89 MiB`), after 20×50 KiB ingest `42.25 MiB`, `list_folder_tree` ×50 avg **`0.025 ms`** (no memory growth), scoped 12/20 retrieval ×30 avg **`1.144 ms`** (no memory growth).
- **Scale Check (`scripts/scale_check.py`, Waitress, 1,000 synthetic docs)**:
  - Startup: `353.44 ms`, Idle: `40.1 MiB` (`41,032 KiB`)
  - 10 docs: `0.408 ms` retrieval, `44.7 MiB` RSS
  - 100 docs: `0.84 ms` retrieval, `45.8 MiB` RSS
  - 500 docs: `2.879 ms` retrieval, `49.9 MiB` RSS
  - 1,000 docs: `5.485 ms` retrieval, `57.1 MiB` RSS (`58,436 KiB`)

### Batch 8B Hardening Additions

- **Follow-up context privacy (`messages.scope_hash`)**: Each user question stores a compact canonical scope fingerprint (`"all"` or `"sel:<sha256>"`). `follow_up=True` is permitted only when the previous question's `scope_hash` is non-NULL and matches the current request's fingerprint. Legacy/unknown-scope questions fail closed (`409`). Preview and confirm both revalidate `scope_hash` and `(id, content, scope_hash)` tuples. The frontend `#follow-up` checkbox disables/unchecks dynamically when scope changes or the prior question lacks a scope hash.
- **Migration hardening (`tests/test_batch8b_hardening.py`)**: Verified v1 → v2 migration with active uncheckpointed WAL data, owner auth preservation, legacy duplicate preservation, historical citations, repeated idempotent startup, malformed/future schema rejection without overwriting, legacy v1 backup restore with session invalidation, and `VmHWM` memory measurement fix in `scripts/benchmark.py`.

---

## 5. Safe Railway Upgrade Instructions

1. **Take an off-platform backup first** from the existing v1 deployment using `scripts/backup.py` and verify it locally with `scripts/diagnose.py` or a test restore.
2. Review and merge the Batch 8 commit into `main` only after independent review (including Chromium and Node.js testing).
3. On Railway deploy, `app/storage.py:check_startup()` permits the existing schema v1 database (with owner `id=1`), and `app/database.py:init_db()` migrates v1 → v2 inside a single `BEGIN IMMEDIATE` transaction.
4. **Post-deploy checks**:
   - Confirm `/health` returns `{"status": "ok"}`.
   - Log in and verify existing documents, conversations, and historical citations are intact (all documents appear unfiled at root; existing conversations default to `All documents`).
   - Run `python scripts/diagnose.py` inside the container to verify schema version `2`, foreign keys, and FTS5 integrity.
5. **Rollback / Application-Version Downgrade**:
   - **Automatic transactional migration rollback**: If `init_db()` fails mid-migration, SQLite rolls back the `BEGIN IMMEDIATE` transaction so the database stays untouched at `v1`.
   - **Downgrading from `v2` back to `v1` (`e154219`)**: The previous `v1` `scripts/restore.py` refuses in-place replacement of a `v2` database with `"Unsupported schema version."` Preserve the original `v2` database/volume untouched (never delete it or edit `schema_migrations` manually). Instead, restore the verified pre-upgrade `v1` backup into a **fresh protected data directory** and point the `v1` application at that directory.

### Batch 8C Independent Review Remediation

- **`tests/workspace.js` CI fix**: Initialized `Element.value = ""` and `Element.checked = false`, added synchronized `className` getter/setter, and awaited an event-loop turn (`setImmediate`) after `applyDocs([3])` and `applyDocs("all")` so `PUT /api/conversations/7/scope` is deterministically queued before `next()`.
- **Cross-tab stale inference scope fix (`app/routes.py`, `app/static/js/app.js`)**: `POST /api/inference/preview` now rejects explicit scope IDs that differ from the conversation's persisted scope (`409`), and `POST /api/inference/confirm` revalidates the conversation's persisted scope fingerprint immediately before `provider.generate()` (`409`, zero provider calls). Client-side `scopeApplyBtn` tracks a sequence counter and reverts UI state with an error banner if `PUT /api/conversations/<id>/scope` fails.
- **Follow-up eligibility after reload**: `index()` now emits `data-current-scope-hash` alongside `data-last-q-scope-hash`, and `app.js` initializes `scopeChangedSinceLastQuestion` by comparing them so mismatched scopes keep `#follow-up` disabled after page refresh.
- **Deleted document selection state**: `index.html` now populates `data-scope-ids` with `active_document_ids` (not deleted IDs), displays missing counts clearly (e.g., `1 of 19 documents (1 missing)` or `0 documents selected (1 missing)`), disables Search/Generate when zero active selected docs remain, and preserves restricted mode without broadening.
- **Regression tests**: Added `test_cross_tab_stale_inference_scope_rejected_before_dispatch` and `test_followup_reload_hashes_and_deleted_document_state` in `tests/test_batch8b_hardening.py`.

---

## 6. Remaining Limitations

- Node.js was unavailable in this environment, so `tests/workspace.js` (updated for Batch 8) and `tests/settings.js` were skipped and must be executed in an environment with Node.js.
- Real Chromium desktop/mobile UI testing for the new folder sidebar and hierarchical scope popover has not been run yet.
- Docker lifecycle verification and live Railway upgrade have not been executed for Batch 8.
