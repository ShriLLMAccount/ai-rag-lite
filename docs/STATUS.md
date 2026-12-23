# ai-rag-lite Development Status

**Milestone:** Phase 1 — Functional MVP + Batch 1B verification

**Last Updated:** 2026-12-22

## Completed

- Repository isolation verified (`ShriLLMAccount/ai-rag-lite`).
- Isolated `.venv` created with minimal dependencies (`Flask`, `waitress`, `pytest`).
- SQLite + FTS5 schema v1 with foreign keys, idempotent init, and startup FTS5 verification.
- Single-user authentication (`scrypt`, expiring server-side sessions, CSRF, `HttpOnly`/`SameSite=Lax`, login throttling, trusted host validation).
- Deterministic overlapping chunking (~1,200 chars, ~150 overlap).
- Document upload validation (`.txt`/`.md`, UTF-8, 1 MiB cap, binary/empty checks) and atomic deletion with FTS5 cleanup.
- Safe FTS5 + BM25 retrieval with deterministic tie-breaking and optional document scope.
- Bounded RAG context builder (no filenames/paths/history sent) with prompt-injection hardening.
- Extensible provider registry with `mock` and `gemini` (HTTPS, header key, timeouts, bounded read, redirect rejection, error handling).
- Browser UI (Jinja2 + CSS light/dark theme + minimal vanilla JS, preview-and-confirm modal bound to single-use `preview_id`, duplicate-submit guard).
- Batch 1 privacy/inference/security remediation verified:
  - Server-side single-use, expiring, session-bound `PreviewStore` wired end-to-end between `/api/inference/preview` and `/api/inference/confirm`.
  - Exact evidence and document identity revalidation at confirm time (rejects missing, deleted, or modified chunks with `409`).
  - Frontend passes `preview_id` and clears it on cancel/close.
  - External inference policy enforced (`403`) even before preview claiming.
  - Duplicate `request_id`, reused `preview_id`, and concurrent inference prevented (`409`).
  - Atomic settings updates (`BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`) with strict JSON boolean/int validation.
  - Gemini provider hardened with `_NoRedirectHandler` blocking HTTP redirects and dependency-injectable `transport`.
  - Unsupported citation label detection with persistent warning appended to saved assistant messages.
- CLI scripts: `scripts/init_owner.py`, `scripts/benchmark.py`.
- Batch 1B verified against `244f0c6`. Fixed the concurrency fixture, stale workspace responses, offline search rollback and source revalidation, invalid scope handling and silent short Gemini HTTP reads.
- 54 tests passed offline with zero failures or skips, including Node workspace behavior tests. The JavaScript test skips if Node is missing from PATH. Git whitespace checks passed.
- Synthetic benchmark verified under 512 MB budget (`peak_rss_bytes` 57,167,872 bytes excluding browser, mean retrieval 1.807 ms, reported p95 2.117 ms).
- Public documentation: `README.md`, `docs/ARCHITECTURE_AND_SECURITY.md`, `.env.example`, `.gitignore`.

## Readiness

[Independent Batch 1B review](CODEX_BATCH1B_REVIEW.md) records the baseline failure, corrections, measurements and limitations. Ready for offline mock and limited legacy hardware trials. Private offline use requires trusted storage and acceptance of retained conversation excerpts. Before synthetic live testing, check the intended model and smoke-test the mock preview and confirmation flow in a real browser. Hold ordinary use pending browser checks, access to older records, duplicate evidence and retention review.

## Not Yet Verified / Deferred

- Live Gemini Developer API call (intentionally skipped; only mocked HTTP tests run).
- Real browser UI smoke test (automated HTTP client tests ran; no headless browser invoked).
- Legacy 2010–2014 laptop hardware testing (benchmarked on WSL2 x86_64 Linux only).
- Deferred features: embeddings/hybrid search, Colab/OpenRouter/OpenAI-compatible/local providers, PDF/DOCX/OCR, Docker, multi-user accounts.

## Resume Commands

```bash
source .venv/bin/activate
pytest -v
python scripts/benchmark.py
python scripts/init_owner.py   # first time only
python run.py
```
