# Known Limitations

`ai-rag-lite` is a lightweight, independent, single-user project intended for
personal and experimental workloads. It is **not** certified as
production-ready.

## Supported Functionality & Requirements

- **Runtime**: Python 3.11+ compiled with SQLite FTS5 (`ENABLE_FTS5`) and `scrypt` support.
- **Dependencies**: Flask and Waitress (runtime); pytest (development). Optional Node.js is only needed to execute the standalone JavaScript behavioral test harnesses.
- **Document formats**: UTF-8 `.txt` and `.md` files up to 1 MiB each. PDF, DOCX, HTML, images, and OCR are not supported.
- **Deployment modes**: Native foreground Waitress bound to `127.0.0.1` (default), optional Docker Compose published to loopback, and optional Railway preparation (unverified).
- **Resource expectations**: Synthetic benchmark (20 docs × ~50 KiB, 30 queries) measured peak RSS around 47–57 MB for app + driver combined (well under the 512 MB budget), excluding browser memory. Actual usage scales with corpus size and concurrent browser tabs.

## Retrieval Quality Limitations

- **Keyword-based search only**: Uses SQLite FTS5 + BM25; there are no semantic embeddings or hybrid vector search.
- **Paraphrases and synonyms**: Queries phrased differently from document text may miss relevant excerpts.
- **False positives**: In the repository evaluation (52 answerable, 10 negative questions), Recall@4 was 96.15%, but 5 of 10 negative questions still returned excerpts.
- **Citation checks are structural**: Matching `[S1]` labels confirm reference format, not factual correctness or absence of contradictions.

## External Provider & Privacy Limitations

- **Gemini not live-verified**: The `gemini` provider is tested via mocked HTTP only. Real API calls, billing/quota errors, and model availability have not been verified.
- **No automatic fallback**: External provider failures report an error rather than switching providers.
- **Data leaves the machine on confirmed external requests**: Even with explicit preview-and-confirm, external inference sends the question, selected excerpts, and (if opted in) one prior question to a third-party service. Only send public or synthetic data to free external tiers.
- **Heuristic credential guard**: The optional follow-up filter checks for recognized credential patterns and configured secrets, but cannot catch every possible secret.
- **Interrupted requests**: A network timeout cannot prove a remote provider did not process or bill a request.

## Storage, Backup & Security Limitations

- **No encryption at rest**: SQLite databases, WAL files, and exported backups contain plaintext documents, conversations, and salted `scrypt` password hashes. Rely on OS full-disk encryption and strict file permissions (`0700` dir / `0600` files on POSIX).
- **Single-user, local-first design**: No multi-user accounts, RBAC, or public registration. Do not expose directly to a LAN or public internet without TLS and a hardened reverse proxy.
- **Cooperative instance lock**: `backup.py` and `restore.py` coordinate with `run.py` and `init_owner.py`, not arbitrary external SQLite tools.
- **Offline restore only**: Restoring requires stopping the server. There are no web backup/restore endpoints.
- **Forensic erasure not guaranteed**: Deleting a document removes its searchable chunks, and optional excerpt purge removes linked `message_sources` rows, but SQLite pages, journals, backups, open browser tabs, and prior transmissions may retain data.
- **Storage warnings are advisory**: `AI_RAG_LITE_STORAGE_MB` / `AI_RAG_LITE_WARN_PERCENT` warn in Settings and never evict data.

## Verified vs. Unverified Environments

| Area | Status |
| --- | --- |
| Automated pytest suite (82 passed, 2 skipped without Node.js) | Verified locally (Python 3.14.4) |
| Schema v1 → v2 migration, rollback & legacy v1 backup restore | Verified locally |
| Virtual folders, bulk move & 12-of-20 multi-document isolation | Verified locally |
| Chromium desktop & mobile workflows for Batch 8 selector/folders | **Unverified** (browser/Node unavailable locally) |
| Node.js JS behavioral harnesses (`tests/workspace.js`, `tests/settings.js`) | **Unverified** (Node.js unavailable locally; `tests/workspace.js` needs selector update) |
| Backup, offline restore, session invalidation, DB integrity | Verified |
| Synthetic benchmark (~43 MiB current RSS; 57 MiB Waitress RSS at 1,000 docs) & Recall@4 (96.15%) | Verified locally |
| Physical older/legacy laptop hardware | **Unverified** |
| Non-Linux native production hosting / fresh network install | **Unverified** |
