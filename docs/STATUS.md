# ai-rag-lite development checkpoint

Updated 2026-12-22 · Batch 6 complete · Ready for commit and development pause

## Resume here

Branch `main` has Batch 5 committed and pushed at `e1ffe735b2d4296bd4cf8d4e27c0f911993ec511`, plus a local commit `bb7d276` adding `deployment.env.example`. Batch 6 changes are in the working tree (uncommitted and unpushed). Two pre-existing untracked independent review files (`docs/CODEX_BATCH1B_REVIEW.md`, `docs/SONNET_ENGINEERING_REVIEW.md`) are preserved untouched.

Start with `git status -sb` and `git diff --stat`. No Git tags, GitHub releases, remote workflow runs, Docker builds, cloud deployments, or live inference calls were performed in Batch 6.

## Completed batches

- [x] **Batch 1B (`eda89e0`)**: Security and atomicity remediations; 54 tests passing.
- [x] **Batches 2 & 3 (`178cdc6`)**: Document and conversation pagination/filtering, inspection preview, renaming, duplicate detection, optional excerpt purge, retrieval refinements.
- [x] **Batch 4 (`5666943`)**: Provider registry, mocked `gemini` HTTPS provider, preview-and-confirm workflow, synthetic diagnostic, bounded follow-up context, citation label checks.
- [x] **Batch 5 (`e1ffe73`)**: Native setup script, liveness/diagnostics scripts, live backup and verified offline restore with recovery snapshot and session invalidation, persistent DB guard, Settings storage warnings, Docker/Compose/Railway preparation.
- [x] **Batch 6 (working tree)**: Packaging corrections (`deployment.env.example` verified in repo, singular/plural count formatting fixed in Settings, README/docs updated), GitHub Actions CI workflow (`.github/workflows/ci.yml`), manual Docker verification workflow (`.github/workflows/docker-verify.yml`), release docs (`CHANGELOG.md`, `docs/RELEASE_CHECKLIST.md`, `docs/KNOWN_LIMITATIONS.md`), and updated checkpoint.

## Verified baseline and Batch 6 results

- **Independent verification (pre-Batch 6 baseline `e1ffe73`)**:
  - 73 automated tests passing.
  - Real Chromium browser workflows passing, including Batch 5 desktop and mobile Settings storage panel and storage warning behavior.
  - Backup/restore, previous database compatibility, session invalidation following restore, DB integrity, and graceful shutdown passing.
  - Peak benchmark memory ~47 MB (and ~57 MB combined app + driver RSS reported in Batch 5 WSL2 run; both well under 512 MB budget).
  - Repository evidence Recall@4 of 96.15% on 52 answerable questions (5 of 10 negative questions still returned excerpts).
- **Batch 6 local verification**: Recorded directly in the Batch 6 completion report (see below for exact offline commands). Node.js and Docker are not installed on this local machine, so the Node harnesses and both GitHub Actions workflows could not be executed locally.

## Operational state

- Schema v1 remains unchanged.
- `APP_VERSION` in `app/config.py` remains `0.1.0` (candidate release documentation targets `v0.1.0-rc.1`).
- External inference defaults off. Native startup defaults to `127.0.0.1:8080`.
- Container startup sets `AI_RAG_LITE_REQUIRE_DB=1` and requires an initialized database and owner on `/data`.
- Backups contain plaintext data and salted `scrypt` password hashes; keep them private.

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
