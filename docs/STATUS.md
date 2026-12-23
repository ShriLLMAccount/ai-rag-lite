# ai-rag-lite development checkpoint

Updated 2026-12-22 · Batch 5 complete · Batch 6 has not started

## Resume here

At handoff, branch `main` is based on `5666943c75917bc09278e8d6a2389622fa75c745`. Batch 5 is in the working tree, uncommitted and unpushed. Start with `git status -sb` and `git diff --stat`. Inspect new files separately as Git omits untracked files from that diff. Two untracked independent reviews predate this batch. Preserve them. No container, cloud or physical deployment was performed.

## Completed and verified

- [x] Native foreground startup, loopback health, live WAL snapshot, refusal of restore while running, SIGTERM shutdown, offline replacement and diagnostics passed on disposable WSL2 Linux storage. Setup ran twice offline with existing dependency packages supplied.
- [x] 73 tests passed, up from 68. Both Node harnesses, shell syntax and Git whitespace checks passed. Recovery after injected failure, FTS and foreign-key corruption rejection, session invalidation and owner access are covered.
- [x] Standard benchmark peaked at 57,049,088 bytes for application and driver together. Retrieval averaged 2.230 ms. Browser memory excluded. Repository evidence Recall@4 stayed at 96.15% on 52 answerable questions. Five of ten negatives still returned excerpts.
- [x] Docker and Compose resources, storage warnings, persistent database guard and Railway instructions are present. Compose YAML and port/volume values were checked statically.

See [Batch 5 verification](BATCH5_REPORT.md), [installation](INSTALLATION.md), [backup and restore](BACKUP_AND_RESTORE.md) and [deployment](DEPLOYMENT.md).

## Operational state

Schema v1 remains unchanged. External inference defaults off. Native startup defaults to loopback. Use the same dedicated data directory for every command. Container startup requires an existing initialized database and owner. If that check fails, check the mount before creating anything. Restore requires a stopped server. Explicit replacement creates a separate recovery snapshot. Backups contain sensitive plaintext and owner hashes.

## Remaining verification

1. Check the storage panel and warnings in a disposable browser profile. Independent Chromium desktop and mobile workflows and simulated Gemini passed on the Batch 4 baseline only.
2. When separately authorized and an engine is available, verify image build, UID 10001 volume access, persistence and native-to-container restore using synthetic data. Docker was unavailable here.
3. Railway volume permissions, HTTPS, sleeping and redeployment remain untested. Physical laptop performance and live Gemini also remain unverified. No deployment or provider access is implied by this handoff.

## Optional offline recheck after changes

Use a project virtual environment with development requirements and Node on PATH. Run from a clean checkout without a real .env file.

```sh
sandbox=$(mktemp -d)
export HOME="$sandbox" XDG_DATA_HOME="$sandbox/xdg" AI_RAG_LITE_DATA_DIR="$sandbox/data"
.venv/bin/python -m pytest -q
.venv/bin/python scripts/evaluate.py
.venv/bin/python scripts/benchmark.py
sh -n scripts/setup.sh
git diff --check
```

Earlier evidence is in [Batch 4](BATCH4_REPORT.md) and [Batches 2 and 3](BATCH2_BATCH3_REPORT.md).
