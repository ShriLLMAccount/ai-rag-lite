# Batch 2 and Batch 3 engineering report

2026-12-22 · main · baseline eda89e0699cf72bc8dfd948b19fcd7fba9101b30

## Scope and evidence

The starting tree had two untracked local reviews. Both were left unchanged. The baseline passed 54 tests. Batch 2 passed 59. The final suite passed 62 with no skips, including the Node event harness. All application storage, home and XDG locations were disposable. Test credentials, corpora and inference were synthetic. The server workload used only loopback HTTP. No dependencies were added.

- Library pages expose previously hidden documents and chats. Tests exercise 101 documents, 51 conversations, filtered totals, inspection, selecting and deleting the oldest record, final-page clamping, rename authorization and 405 messages with an intervening insert.
- The upload race test uses two connections and a barrier. Exactly one identical insert succeeds. Existing copies remain individually searchable. A separate deletion test checks both saved offline and generated source cards while preserving the answer and unrelated evidence.
- Contention tests hold a real SQLite write lock and shorten only the test connection's wait. Rollback, deletion interleaving, malformed JSON, oversized IDs, invalid Unicode, authentication and CSRF checks pass.
- New retrieval evaluation covers 52 labeled questions plus ten negatives. See [evaluation and methodology](RETRIEVAL_EVALUATION.md). Evidence Recall@4 rose from 81.73% to 96.15%. Unanswerable hits stayed at 50%.
- Grouped and lowercase citations, missing citations, provider timeout recovery, persistent warnings, settings after restart, truncation and preview consistency have automated coverage. No live provider calls were attempted.
- Browser event tests run production JavaScript with a synthetic DOM and controlled fetch timing. Checks include late search, preview, confirmation and inspection responses, first-chat insertion, deletion disclosure, cancelled purge and session expiration. The previous independent Chromium smoke passed on eda89e0. No browser executable was available here. Native dialogs, focus, copy permissions, scrolling, responsive layout and visual contrast need current browser verification.

## Performance

WSL2 x86-64, Python 3.14.4. Measurements are single runs on development hardware. Browser memory is excluded.

The existing benchmark used 20 approximately 50 KiB documents and 30 questions. Startup including owner setup took 67.59 ms. Ingestion took 39.96 ms total. Retrieval averaged 2.188 ms with script-reported p95 of 2.662 ms. Mock response construction averaged 0.396 ms. Combined app and driver idle RSS was 40,464,384 bytes and peak was 56,827,904 bytes. Database size was 3,080,192 bytes.

The separate Linux scale check starts a fresh Waitress process on ephemeral loopback against a pre-seeded disposable database. Start to bound port took 203.43 ms. It uses roughly 2 KiB documents, 605 starting messages and 20 direct retrievals, 20 persisted HTTP searches, 20 library pages and four history pages per stage. Latency below measures direct retrieval. Ingestion is the incremental mean for each stage. Database sizes follow WAL checkpointing.

| Files | Ingest ms/file | Retrieval mean ms | DB bytes | Server RSS KiB |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 0.299 | 0.366 | 352,256 | 45,228 |
| 100 | 0.288 | 0.787 | 1,126,400 | 46,336 |
| 500 | 0.281 | 3.633 | 4,235,264 | 50,912 |
| 1,000 | 0.287 | 5.127 | 8,089,600 | 54,272 |

Linux process status showed idle server RSS of 40,820 KiB and high-water RSS of 57,336 KiB. Current RSS grew by 13,452 KiB from idle to the last sample. Driver high-water RSS was 56,056 KiB separately. These runs meet the 512 MB target under the measured workload. They cannot establish long-run memory stability, maximum-size corpus performance or legacy CPU compatibility.

## Readiness and follow-up

Offline mock and limited legacy hardware trials are ready for controlled testing. Use private data only with external inference off, trusted local storage and accepted history retention. Before synthetic live testing, verify the configured model identifier and repeat real-browser checks with mock inference. Hold ordinary use pending those UI checks and evaluation on a representative corpus. Prioritize browser coverage and false-positive retrieval evaluation in the next batch. No new provider or destructive migration was introduced.
