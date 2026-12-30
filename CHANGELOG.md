# Changelog

All notable changes to `ai-rag-lite` are documented in this file.

The project follows semantic versioning conventions. Runtime version constant
`APP_VERSION` in `app/config.py` is currently `0.1.0`. No Git tag or GitHub
release has been created yet.

## [Unreleased] — Batch 8: Hierarchical Document Management & Multi-Document Retrieval

### Added

- **Schema v2 & Virtual Folders**:
  - New `folders` table with parent-child nesting, `ON DELETE RESTRICT` self-FK, sibling name uniqueness (`COLLATE NOCASE`), and depth/count limits.
  - `documents.folder_id` (`ON DELETE SET NULL`) for moving documents without re-uploading, re-chunking, or rebuilding FTS5.
  - `conversations.scope_mode` (`'all'` | `'selected'`) and `conversations.scope_document_ids` JSON snapshot for per-conversation scope persistence.
  - Transactional v1 → v2 migration in `app/database.py` with rollback on failure and forward-version rejection.
  - Legacy v1 portable backup validation and automatic v1 → v2 migration in `app/maintenance.py:restore()`.
  - `app/storage.py:check_startup()` updated to accept schema `1..SCHEMA_VERSION` so existing v1 volumes migrate cleanly on startup.
- **Virtual Folder Service & APIs** (`app/services/folders.py`, `app/routes.py`):
  - `GET/POST /api/folders`, `PATCH/DELETE /api/folders/<id>`, `GET /api/folders/<id>/document-ids`.
  - `POST /api/documents/move` (bulk), `PATCH /api/documents/<id>`, `GET /api/documents/all-ids`.
  - `GET/PUT /api/conversations/<id>/scope`.
  - Document library sidebar controls: breadcrumbs, folder tree with expand/collapse, create/subfolder/rename/move/delete (preserving docs), single & bulk move, upload into currently selected folder.
- **Hierarchical Multi-Document Retrieval Selector**:
  - Replaced single-document `<select>` with an expandable popover selector supporting folder/subfolder checkboxes, indeterminate states, recursive descendant selection, search filtering without losing hidden selections, `All documents`, `Select all`, `Clear all`, `Apply selection`, and `Cancel`.
  - Empty selection disables search and generation explicitly without broadening to all documents.
- **Multi-Document Backend Scoping**:
  - `retrieve_chunks()` supports `document_ids` with deduplication, empty-list rejection, and temp-table strategy for >500 IDs.
  - Preview and confirm validate chunk membership against the active/previewed scope snapshot and report selected vs. contributing document counts.
- **Tests**: Added `tests/test_folders_and_scoping.py` covering schema v2, v1 migration, rollback, legacy backup restore, folders, cycles, depth limits, 12-of-20 isolation with conflicting facts, >500 temp-table scoping, external payload isolation, CSRF/auth, backup/restore, and hosting-aware wording.

### Changed

- Corrected hosting-aware UI wording in `login.html`, `index.html`, `settings.html`, `app.js`, and `routes.py` to distinguish server-side SQLite retrieval from external AI inference.
- Updated `scripts/evaluate.py` to use named columns on `INSERT INTO documents`.
- Updated `tests/test_deployment.py` and `tests/test_library.py` for schema v2 and the new scope selector.

## [0.1.0-rc.1] — Release Candidate Preparation (Unreleased)

### Added

- GitHub Actions CI workflow (`.github/workflows/ci.yml`) covering Python 3.11,
  3.12, and 3.13, Node.js behavioral harnesses, SQLite FTS5 verification, shell
  syntax checks, retrieval evaluation, and synthetic benchmark memory-budget
  verification.
- Manual GitHub Actions Docker verification workflow
  (`.github/workflows/docker-verify.yml`, `workflow_dispatch` only) for
  non-root runtime, `/data` permissions, missing-DB guard, loopback-only
  publishing, persistence across container recreation, backup, restore, session
  invalidation, and migration checks.
- Release documentation: `CHANGELOG.md`, `docs/RELEASE_CHECKLIST.md`, and
  `docs/KNOWN_LIMITATIONS.md`.
- Deployment configuration template (`deployment.env.example`) tracked in Git
  with safe placeholder values only.

### Changed

- Updated `docs/STATUS.md` to record Batch 5 commit `e1ffe73`, independent
  Chromium verification of the Batch 5 storage interface, and Batch 6 release
  preparation status.
- Updated `README.md` architecture overview to reflect current application
  modules, scripts, and documentation.
- Clarified illustrative `GEMINI_MODEL` comment in `.env.example`.

### Fixed

- Corrected singular/plural count formatting in the Settings storage panel
  (e.g. `1 document · 1 conversation` instead of `1 documents · 1 conversations`)
  and added regression coverage in `tests/test_deployment.py`.

## Prior Completed Development Batches

### Batch 5 (`e1ffe73`)

- Portable native Linux setup script (`scripts/setup.sh`), liveness probe
  (`scripts/health.py`), and offline diagnostics (`scripts/diagnose.py`).
- Online SQLite snapshot backup (`scripts/backup.py`) and verified offline
  restore with recovery copy and session invalidation (`scripts/restore.py`).
- Cooperative instance lock and persistent database startup guard
  (`AI_RAG_LITE_REQUIRE_DB=1`).
- Settings storage usage panel with advisory budget warnings and HTTP 507
  handling for SQLite full errors.
- `Dockerfile`, `compose.yaml`, `.dockerignore`, and Railway deployment
  preparation documentation (`docs/DEPLOYMENT.md`).

### Batch 4 (`5666943`)

- Provider registry architecture with offline `mock` provider and HTTPS
  `gemini` provider (verified via mocked HTTP tests only).
- Explicit preview-and-confirm workflow for external inference, two-step
  synthetic provider diagnostic in Settings, and optional bounded single-turn
  follow-up context.
- Citation label validation and evidence overlap guidance.

### Batches 2 and 3 (`178cdc6`)

- Document and conversation search/filtering, pagination (20 items per page),
  document inspection with paged text preview, conversation renaming, and
  history loading (200 messages per page).
- Duplicate upload detection by SHA-256, optional purge of linked excerpts on
  deletion, and FTS5 retrieval/BM25 refinements.

### Batch 1B (`eda89e0`)

- Remediation of initial security and atomicity findings, expanding regression
  coverage to 54 tests.
