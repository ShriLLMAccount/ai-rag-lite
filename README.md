# ai-rag-lite

A lightweight, self-hosted, independent Retrieval-Augmented Generation (RAG) web application for personal and experimental workloads, designed for older, resource-constrained computers and optional free-tier cloud hosting.

- **Offline-first**: Upload `.txt` and `.md` documents, search with SQLite FTS5 + BM25, and inspect source excerpts with zero external API calls.
- **Privacy-by-default**: External AI inference is disabled by default even if an API key is configured. Every inference request shows an exact preview of the question and excerpts before you confirm transmission.
- **Minimal stack**: Python 3.11+, Flask, Jinja2, Waitress, SQLite FTS5, and minimal vanilla JavaScript. No Node.js build step, no vector database, no PyTorch/GPU, no Docker required.

## Features

- Single-user authentication with salted `scrypt` password hashing, server-side expiring sessions, CSRF protection, `HttpOnly`/`SameSite=Lax` cookies, login throttling, and trusted host validation.
- Filter and page through documents and conversations, inspect documents, rename chats and load older messages.
- Persistent SQLite storage for conversations, messages, documents, ordered chunks, FTS5 search index, source citations, and non-sensitive preferences.
- Transactional document upload (`.txt`, `.md`, UTF-8, up to 1 MiB) and atomic deletion removing chunks and FTS5 entries together.
- Deterministic overlapping chunking (~1,200 chars, ~150 overlap) and safe FTS5 BM25 retrieval with optional document-specific filtering.
- Extensible provider registry with:
  - `mock`: deterministic offline responder for testing and local verification.
  - `gemini`: Google Gemini Developer API provider over HTTPS (`x-goog-api-key` header, timeouts, bounded responses, structured error handling). *(Verified via mocked HTTP tests only; not live-tested with real API credits.)*
- Responsive browser UI with light/dark theme toggle, offline search vs. AI answer distinction, preview-and-confirm modal, and no external CDN dependencies.

## Architecture

```
run.py                      Waitress WSGI entrypoint (binds 127.0.0.1:8080)
app/
  app.py / config.py        (see below)
  __init__.py               Flask app factory, security headers, DB lifecycle
  config.py                 Environment config, private data dir, secret key mgmt
  database.py               SQLite + FTS5 probe, versioned schema v2 & v1->v2 migration, preferences
  maintenance.py            Online backup, verified offline restore (incl. legacy v1 migration), instance lock
  storage.py                Startup database guard and Settings storage estimates
  auth.py                   scrypt hashing, sessions, CSRF, throttling, host check
  routes.py                 HTML pages and JSON API routes
  services/
    chunking.py             Deterministic overlapping text chunker
    folders.py              Virtual nested folders, cycle prevention, recursive IDs, bulk moves
    documents.py            Upload validation, transactional ingest/delete, folder assignment
    retrieval.py            Safe FTS5 + BM25 search, multi-doc scope isolation (>500 temp table)
    context_builder.py      Bounded prompt & preview builder (no filenames/paths)
    conversations.py        Persistent chats, messages, saved retrieval scopes, source references
    preview_store.py        In-memory single-use preview and confirmation records with scope snapshot
  providers/
    base.py                 InferenceProvider interface & error hierarchy
    mock.py                 Deterministic offline mock provider
    gemini.py               Gemini Developer API HTTPS provider
    registry.py             Provider registry & safe status metadata
  templates/                Jinja2 HTML5 templates (base, login, index, settings)
  static/css/style.css      Lightweight stylesheet with light & dark themes
  static/js/app.js          Minimal vanilla JS (no build step, safe DOM APIs)
scripts/
  setup.sh                  Portable native Linux virtual environment setup
  init_owner.py             CLI owner account initialization / password reset
  health.py                 Localhost-only /health liveness probe
  diagnose.py               Offline SQLite integrity, FTS5, and config diagnostics
  backup.py                 Verified online SQLite snapshot export
  restore.py                Offline snapshot verification and atomic restore
  benchmark.py              Repeatable RSS/latency benchmark on synthetic data
  evaluate.py               Labeled synthetic retrieval evaluation
  scale_check.py            Linux loopback server workload
tests/                      pytest suite and Node JS behavioral harnesses
docs/
  STATUS.md                 Current verification and development checkpoint
  INSTALLATION.md           Native Linux installation and troubleshooting
  BACKUP_AND_RESTORE.md     Portable backup and offline restore procedures
  DEPLOYMENT.md             Optional Docker Compose and Railway preparation
  ARCHITECTURE_AND_SECURITY.md
  PROVIDER_INTEGRATION.md   Provider adapter contract and offline test pattern
  RETRIEVAL_EVALUATION.md   Retrieval benchmark methodology and results
  KNOWN_LIMITATIONS.md      Known limitations and unverified environments
  RELEASE_CHECKLIST.md      Pre-release validation checklist
CHANGELOG.md                Release candidate changelog
```

## System Requirements

- Python 3.11 or newer compiled with SQLite FTS5 (`ENABLE_FTS5`).
- Linux (primary target) or Windows (development compatibility).
- No GPU, AVX/AVX2, Docker, or Node.js required.

## Installation

For Debian, Ubuntu, Linux Mint and WSL2, see [native installation](docs/INSTALLATION.md). From a checkout, run `sh scripts/setup.sh`, then `.venv/bin/python scripts/init_owner.py` once and `.venv/bin/python run.py`. The following manual steps also install development tools.

See [backup and restore](docs/BACKUP_AND_RESTORE.md) before updating or moving data, and [optional Docker and Railway preparation](docs/DEPLOYMENT.md) for persistent volumes and HTTPS. Docker is optional. No cloud deployment is required.

Settings reports local storage use and available space. Set AI_RAG_LITE_STORAGE_MB and AI_RAG_LITE_WARN_PERCENT to enable a budget advisory. Run `python scripts/diagnose.py` in the activated environment for offline integrity checks.

### Linux

```bash
git clone https://github.com/ShriLLMAccount/ai-rag-lite.git
cd ai-rag-lite
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

### Windows (PowerShell)

```powershell
git clone https://github.com/ShriLLMAccount/ai-rag-lite.git
cd ai-rag-lite
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

For runtime-only installs, use `requirements.txt` (`Flask`, `waitress`).

## Owner Account Initialization

There are no default passwords and no public registration. Initialize the single owner account from the command line (password entry is hidden):

```bash
python scripts/init_owner.py
```

Stop the application before resetting credentials (which also invalidates active sessions):

```bash
python scripts/init_owner.py --reset
```

## Startup and Shutdown

Start the local server:

```bash
python run.py
```

By default it binds strictly to `http://127.0.0.1:8080` with debug mode and auto-reload disabled. Stop it cleanly with `Ctrl+C`.

## Offline Usage

1. Sign in at `http://127.0.0.1:8080`.
2. Upload one or more UTF-8 `.txt` or `.md` files (max 1 MiB each).
3. Ask a question to run local SQLite FTS5 + BM25 retrieval and inspect source excerpts.
4. Optionally click **Preview & Generate AI Answer** using the built-in `mock` provider to test the citation workflow offline.

### Managing a library

Use **Find** to filter by document title, filename or conversation title. Each list shows 20 items per page. Use **Previous** and **Next** for older items. The scope selector contains the current document page. **All documents** searches the whole library even when the sidebar is filtered. Filter terms can appear in local browser history.

Open a document title for file information and a paged text preview. Identical uploads are refused with the matching title and ID. Different contents can share a filename. The ID distinguishes those records. Use **Edit** to rename a conversation. The newest 200 messages load first. Scroll up to load earlier messages, or use **Latest** to return to the end.

**Deletion and retention.** The × action deletes the document and its searchable chunks. Saved source excerpts, questions and answers remain. To remove linked source cards as well, open the document title and choose **Delete file + linked excerpts** before deleting the document. This requires confirmation. Questions, answers and unrelated history remain. Neither option guarantees forensic erasure.

**Checking answers.** Expand Sources to compare claims with excerpts. Missing and unknown citation labels and token truncation produce persistent warnings. A matching label does not establish factual correctness. Keyword search can return unrelated excerpts or miss paraphrases.

## Optional Gemini Configuration

Copy `.env.example` to `.env` (gitignored) or export variables in your shell:

```bash
export GEMINI_API_KEY="your-key-here"
export GEMINI_MODEL="gemini-2.5-flash"
```

The model identifier above is illustrative. Verify availability for your account before live testing. Output limits are seeded on first initialization and can be changed in Settings.

1. Start `python run.py`.
2. Open **Settings**, select **Google Gemini API**, and check **Allow external AI inference**.
3. Even when enabled, **every** external request shows an exact preview of the question and excerpts and waits for explicit confirmation.

> **Privacy warning:** Only send public or synthetic data to free external inference services.

## Data Storage Locations

Runtime data is stored **outside** the Git repository by default:

- **Linux**: `$XDG_DATA_HOME/ai-rag-lite` or `~/.local/share/ai-rag-lite`
- **Windows**: `%LOCALAPPDATA%\ai-rag-lite`
- **Override**: set `AI_RAG_LITE_DATA_DIR=/path/to/private/dir`

This directory contains `ai_rag_lite.sqlite3` (and WAL sidecar files) plus the auto-generated `secret_key` (mode `0600` on POSIX).

## Testing & Benchmarking

Run the automated test suite (blocks all unexpected external network calls):

```bash
.venv/bin/pytest -v
```

Run the repeatable performance benchmark (uses a temporary database, 20 synthetic ~50 KiB docs, 30 queries, and mocked inference):

```bash
.venv/bin/python scripts/benchmark.py
```

With a recent Node runtime on PATH, pytest also executes the workspace event tests. Without Node this test is skipped. Node is optional for running the application.

```bash
python scripts/evaluate.py --compare
python scripts/scale_check.py  # Linux only, starts a disposable loopback server
```

See [retrieval evaluation](docs/RETRIEVAL_EVALUATION.md) for expected evidence, measurements and limitations.

## Security Considerations & Limitations

See [docs/ARCHITECTURE_AND_SECURITY.md](docs/ARCHITECTURE_AND_SECURITY.md) for the full storage security model.

- **No encryption at rest**: SQLite database files are stored as plaintext protected by OS file permissions (`0700` dir / `0600` files on POSIX). Use full-disk encryption if storing sensitive data.
- **Local-only design**: Intended strictly for `127.0.0.1`. Do not expose directly to a LAN or public internet without TLS and a hardened reverse proxy.
- **Untrusted content**: Uploaded documents and model outputs are escaped in HTML/DOM and framed with prompt-injection-resistant system instructions.
- **No automatic fallback**: If an external provider fails, the app reports the error instead of silently switching providers.

## Roadmap (Future Phases)

- Additional providers: Google Colab notebook inference, OpenRouter, OpenAI-compatible endpoints, optional local inference
- Optional semantic embeddings and hybrid search (behind `RetrievalBackend` protocol)
- Additional document formats (PDF, DOCX) and additional import tools

## Provider checks and follow-ups

Settings shows local or external classification, configuration, model, output budget and timeout. **Configured** only means local configuration is present. Save settings first. **Preview synthetic provider test** shows a fixed request. Only confirmation runs it. An external check may consume quota and sends no documents or history. It does not verify answer quality. Confirm that your chosen model is available before testing. No live provider verification has been performed.

For a follow-up, check **Include previous question** before searching. This uses one previous user question (up to 500 characters) to help resolve references. Preview shows it before generation. The option defaults off and resets after a successful search. For private topics, leave it off and restate only the necessary information. Never include credentials.

Limited keyword overlap is a suggestion to refine the question or inspect evidence. It does not hide results or block generation. Sources may disagree. Check each excerpt even when citation labels match.

See [provider integration](docs/PROVIDER_INTEGRATION.md) for the offline adapter example and test contract.
