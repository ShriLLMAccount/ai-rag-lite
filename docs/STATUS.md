# ai-rag-lite development checkpoint

Updated 2026-12-30 · Batch 8C remediations applied (uncommitted on `feature/folders-multi-document`, base `e0925c1`)

## Resume here

Baseline HEAD is `e154219` on branch `feature/folders-multi-document`. All Batch 8 changes are in the working tree (uncommitted and unpushed, since `main` is linked to the live Railway deployment). Pre-existing untracked review files (`docs/CODEX_BATCH1B_REVIEW.md`, `docs/SONNET_ENGINEERING_REVIEW.md`, `.kilo/`) are preserved untouched.

## Completed batches

- [x] **Batch 1B (`eda89e0`)**: Security and atomicity remediations; 54 tests passing.
- [x] **Batches 2 & 3 (`178cdc6`)**: Document and conversation pagination/filtering, inspection preview, renaming, duplicate detection, optional excerpt purge, retrieval refinements.
- [x] **Batch 4 (`5666943`)**: Provider registry, mocked `gemini` HTTPS provider, preview-and-confirm workflow, synthetic diagnostic, bounded follow-up context, citation label checks.
- [x] **Batch 5 (`e1ffe73`)**: Native setup script, liveness/diagnostics scripts, live backup and verified offline restore with recovery snapshot and session invalidation, persistent DB guard, Settings storage warnings, Docker/Compose/Railway preparation.
- [x] **Batch 6 (`e154219`)**: Automated CI, Docker verification workflows, release preparation, and UI corrections.
- [x] **Batch 8 (working tree)**: Schema v2 & transactional v1→v2 migration, legacy v1 backup restore migration, virtual nested folders with cycle prevention and non-destructive deletion, bulk/single document move without re-indexing, hierarchical multi-document retrieval selector with indeterminate states & recursive descendant selection, persistent per-conversation scope snapshots, backend multi-document retrieval with >500 temp-table strategy, preview/confirm scope enforcement, hosting-aware UI wording corrections, and `tests/test_folders_and_scoping.py`.

## Batch 8 local verification

- **pytest**: `87 passed, 2 skipped` (Python 3.14.4; 2 skips are JS harnesses requiring Node.js, which is not installed in this environment).
- **Retrieval evaluation** (`scripts/evaluate.py`): Recall@1 `0.9135`, Recall@3 `0.9615`, Recall@4 `0.9615`, MRR@4 `0.9615`, mean `0.282 ms`, p95 `1.112 ms`.
- **Standard benchmark** (`scripts/benchmark.py`, 20 × 50 KiB docs, 30 queries): Startup `93.1 ms`, ingestion `2.47 ms/doc`, retrieval avg `2.646 ms` (p95 `3.054 ms`), idle RSS `39.0 MiB`, current RSS `43.3 MiB`, peak RSS (`VmHWM`) **`54.4 MiB`** (fixed `ru_maxrss` parent-inheritance artifact).
- **Scale check** (`scripts/scale_check.py`, Waitress, 1,000 synthetic docs): Startup `353.44 ms`, idle `40.1 MiB`, 1,000-doc retrieval avg `5.485 ms`, Waitress RSS `57.1 MiB` (`58,436 KiB`).
- **Batch 8C remediations**: Fixed `tests/workspace.js` fake DOM (`value`, `checked`, `className`) and `PUT /scope` `setImmediate` sequencing; added server-side cross-tab scope revalidation on preview and confirm (`409`, zero provider calls) plus client PUT rollback/seq guard; fixed follow-up eligibility after page reload (`data-current-scope-hash` vs `data-last-q-scope-hash`); fixed deleted-document active/missing counts and empty-active disabling; clarified transactional migration rollback vs. fresh-directory v1 downgrade docs.
- **Unverified locally**: Executing `tests/workspace.js` and `tests/settings.js` (Node.js unavailable), real Chromium browser automation, Docker image build, Railway deployment upgrade, and live Gemini API calls.

## Operational state

- Schema version is now `2` (backward-compatible migration from `1`).
- `app/storage.py:check_startup()` accepts schema `1..2` when `AI_RAG_LITE_REQUIRE_DB=1` so existing v1 volumes migrate transactionally on startup.
- `APP_VERSION` in `app/config.py` remains `0.1.0`.
- External inference defaults off. Native startup defaults to `127.0.0.1:8080`.
- See [Batch 8 report](BATCH8_REPORT.md) for detailed APIs, migration/rollback behavior, and safe Railway upgrade steps.

## Remaining unverified items and future work

1. **Docker runtime verification**: Execute `.github/workflows/docker-verify.yml` manually on GitHub Actions (or locally with Docker) to confirm image build, UID 10001 `/data` permissions, persistence, backup/restore, session invalidation, and migration.
2. **Railway deployment verification**: Volume ownership (UID 10001), HTTPS, `AI_RAG_LITE_TRUSTED_HOSTS`, sleeping, restart, and off-platform backup/restore remain untested.
3. **Live Gemini validation**: Verify model availability, quota/error handling, and response quality with synthetic data only.
4. **Physical legacy laptop testing**: Measure startup time, RAM, and browser responsiveness on target older hardware.
5. **Optional Google Colab inference** (deferred).
6. **Optional semantic embeddings / hybrid search** (deferred).
7. **Retrieval false-positive improvements** (deferred; 5/10 negatives currently return excerpts).

## Local offline verification commands

Use a project virtual environment with `requirements-dev.txt` (and Node.js on `PATH` to execute the JS harnesses). Run from a clean checkout without a real `.env` file:

```sh
sandbox=$(mktemp -d)
export HOME="$sandbox" XDG_DATA_HOME="$sandbox/xdg" AI_RAG_LITE_DATA_DIR="$sandbox/data"
.venv/bin/python -m pytest -v
.venv/bin/python scripts/evaluate.py
.venv/bin/python scripts/benchmark.py
sh -n scripts/setup.sh
git diff --check
```

See [Batch 5 report](BATCH5_REPORT.md), [known limitations](KNOWN_LIMITATIONS.md), [release checklist](RELEASE_CHECKLIST.md), [installation](INSTALLATION.md), [backup and restore](BACKUP_AND_RESTORE.md), and [deployment](DEPLOYMENT.md).
