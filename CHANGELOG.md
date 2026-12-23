# Changelog

All notable changes to `ai-rag-lite` are documented in this file.

The project follows semantic versioning conventions. Runtime version constant
`APP_VERSION` in `app/config.py` is currently `0.1.0`. No Git tag or GitHub
release has been created yet.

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
