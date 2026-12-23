# Release Checklist (`v0.1.0-rc.1`)

Use this checklist before cutting any tag or publishing a release candidate.
`ai-rag-lite` is a lightweight independent project for personal and
experimental workloads. Do **not** describe it as production-ready.

## Pre-Release Automated Checks

- [ ] Working tree is clean with only intended release files committed.
- [ ] `.github/workflows/ci.yml` passes on `main` across Python 3.11, 3.12, and 3.13.
- [ ] Both Node behavioral harnesses (`tests/workspace.js`, `tests/settings.js`) executed and passed (not skipped).
- [ ] Retrieval evaluation (`scripts/evaluate.py`) completes without regression.
- [ ] Synthetic benchmark (`scripts/benchmark.py`) reports `within_512mb_budget: true`.
- [ ] Shell syntax check (`sh -n scripts/setup.sh`) passes.
- [ ] `git diff --check` reports no whitespace errors.
- [ ] All internal Markdown links resolve and no private paths or credentials appear in tracked files.

## Optional / Deferred Runtime Validations

Complete these separately before claiming support for each environment:

- [ ] Run `.github/workflows/docker-verify.yml` manually (`workflow_dispatch`) and confirm all container lifecycle, persistence, backup, restore, session invalidation, and migration steps pass.
- [ ] Rehearse native Linux installation from a fresh checkout with network package installation on Debian/Ubuntu/Mint.
- [ ] Validate real Google Gemini inference using a disposable synthetic dataset, confirming model availability, quota handling, and error reporting.
- [ ] Test memory usage, startup time, and browser responsiveness on physical older/legacy hardware.
- [ ] Test Railway deployment only if cloud hosting is desired (volume ownership for UID 10001, HTTPS, `AI_RAG_LITE_TRUSTED_HOSTS`, sleeping, restart, backup, and off-platform restore).

## Versioning & Metadata

- [ ] Confirm `APP_VERSION` in `app/config.py` matches the intended release (`0.1.0` for `v0.1.0-rc.1` or update if explicitly decided by the owner).
- [ ] Confirm `CHANGELOG.md` and `docs/STATUS.md` accurately reflect verified vs. unverified items.
- [ ] Confirm no license changes were made without explicit owner authorization.
- [ ] Only the repository owner should create Git tags or GitHub releases.

## Resuming Development After Pause

1. Inspect `git status -sb`, `git log -n 5 --oneline`, and `docs/STATUS.md`.
2. Activate or recreate the virtual environment (`sh scripts/setup.sh` or `pip install -r requirements-dev.txt`).
3. Run the offline verification suite with a disposable `AI_RAG_LITE_DATA_DIR` (see `docs/STATUS.md`).
4. Review `docs/KNOWN_LIMITATIONS.md` before choosing the next milestone.
