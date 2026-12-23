# Architecture & Security Model

## Database Schema (Version 1)

| Table | Purpose |
| --- | --- |
| `schema_migrations` | Tracks applied schema version (`1`). |
| `users` | Single owner account (`CHECK (id = 1)`), salted `scrypt` password hash. |
| `sessions` | Server-side sessions storing `sha256(token)`, CSRF token, and expiry. |
| `login_attempts` | Bounded throttling log per remote address. |
| `conversations` | User-scoped chat threads. |
| `messages` | Ordered messages (`user`/`assistant`; `question`, `offline_search`, `ai_answer`, `error`). |
| `documents` | Uploaded `.txt`/`.md` metadata, SHA-256, and original UTF-8 text. |
| `document_chunks` | Deterministic ordered chunks linked by `ON DELETE CASCADE`. |
| `chunks_fts` | External-content SQLite FTS5 virtual table (`unicode61 remove_diacritics 2`). |
| `message_sources` | Historical source excerpts/labels cited by assistant messages. |
| `preferences` | Non-sensitive app settings only (never stores API keys). |

## Storage Security Model & Limitations

- Runtime data is stored outside the Git repository (`AI_RAG_LITE_DATA_DIR`, defaulting to `~/.local/share/ai-rag-lite` on Linux or `%LOCALAPPDATA%\ai-rag-lite` on Windows).
- On POSIX systems, the data directory is set to `0700` and `secret_key` / database files are set to `0600`.
- **SQLite is NOT encrypted at rest.** Any OS user or process with filesystem read access to your data directory can read stored documents and conversations. Use OS full-disk encryption if needed.
- Session tokens are stored as SHA-256 digests so reading `sessions` alone does not yield active bearer cookies.
- API keys (`GEMINI_API_KEY`) are read from environment variables on the server only and are never written to SQLite, templates, JS, URLs, or logs.

## Document Deletion & Data Retention

- Deleting a document atomically removes its `documents` row, its `document_chunks` rows, and its `chunks_fts` full-text search index entries, and sets `document_id` and `chunk_id` foreign keys in `message_sources` to `NULL`.
- Previously saved conversation excerpts (`message_sources.excerpt`) and generated AI answers (`messages.content`) that referenced the deleted document remain in SQLite conversation history unless the corresponding conversations are also deleted.
- Deleted documents and chunks cannot be used for new searches, previews, or confirmed inference requests.

## Request & Privacy Boundaries

1. User asks a question -> local FTS5 + BM25 search runs offline.
2. External inference is disabled by default even when `GEMINI_API_KEY` is set.
3. Preview step revalidates selected `chunk_id`s against SQLite (rejecting missing/deleted sources with HTTP `400`) and constructs a bounded payload (`<= 2,000` char question, `<= 4,800` chars evidence, `<= 4` chunks) without filenames, paths, credentials, or prior chat history.
4. Confirm step requires `confirmed: true`, deduplicates `request_id`, enforces a single active inference request lock, revalidates settings and sources, and persists the response or structured error without falling back to another provider.
