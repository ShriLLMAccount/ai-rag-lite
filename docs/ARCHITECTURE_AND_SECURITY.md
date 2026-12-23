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

## Library and history access

Authenticated library endpoints accept one-based `page`, `limit` (1–100) and literal case-folded `q`. Responses distinguish the total count from filtered matches. The workspace shows 20 rows per list ordered by descending timestamp and ID. Offset pages can shift during concurrent edits and clamp to the last populated page. Filter text appears in local navigation URLs and may remain in browser history. The document selector lists the current document page. An empty selection searches the whole library.

`GET /api/documents/<id>?page=1` returns metadata, a sanitized filename and at most 4,000 characters. Conversation history uses an exclusive `before` message ID with up to 200 messages per request in chronological order. Authenticated renames use PATCH with CSRF. Searches run retrieval outside the write lock and save the conversation, title, question, result and revalidated sources together. Busy or locked SQLite operations return 503 with Retry-After. Retry with a fresh preview if confirmation was consumed. A storage failure after provider dispatch cannot undo transmission.

## Duplicate handling and retention

Initialization adds a non-unique SHA-256 index if absent. Schema version remains 1. Upload hashes cover original bytes. A check under BEGIN IMMEDIATE serializes competing inserts. Identical bytes return 409 with a matching title and ID. Same-name files with distinct bytes are separate records. Existing copies survive. Global search suppresses repeated excerpts and takes evidence from one representative per identical file. Scoped retrieval can use any copy. No automatic re-chunking or content migration occurs.

Ordinary deletion retains the historical source cards described above. The inspection dialog also offers **Delete file + linked excerpts**. After explicit confirmation the DELETE request carries both `purge_excerpts: true` and `confirmed: true`. In the same transaction as document and index deletion, this removes only message_sources rows still linked to that document, including labels, titles, scores and excerpts. It cannot identify links already cleared by earlier deletion. It preserves answers, questions, conversations, other documents and their cards. Old answers may quote the deleted text or cite missing labels. Backups, database pages, SQLite journals, open tabs, in-memory previews and previous transmissions may retain data. Neither action guarantees forensic erasure.

## Retrieval and inference boundaries

New documents use UTF-8 with optional BOM, NFC and normalized line endings. The first and last 12 distinct informative terms survive overlong queries. Quoted English number variants can add up to 24 more terms. BM25 ranks by body text. Titles and filenames are local metadata and are never automatically added to inference prompts. The preview includes the fixed instructions, question, labeled evidence and output limit. Confirmation checks session, single use, provider, model, external policy, token limit and source identity. The provider call holds no SQLite transaction.

Label validation recognizes bracketed S-numbers, case-insensitively, including adjacent and comma- or semicolon-separated groups. Missing, unsupported and truncated response warnings are saved with the answer. Label checks cannot verify factual support or resolve conflicting evidence. Requests to Waitress and Flask are bounded to the file cap plus 64 KiB for multipart overhead.
