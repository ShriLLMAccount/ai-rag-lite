# ai-rag-lite development status

Updated 2026-12-22

## Batch 4

- [x] Baseline 178cdc6 verified with 62 tests. Independent Chromium desktop and mobile-width checks passed on that baseline.
- [x] Provider contract and Gemini parsing changes
- [x] Synthetic diagnostic, optional previous question and evidence guidance implemented
- [x] 68 tests passed including Node. Repository Recall@4 held at 96.15%. Combined benchmark peak was 56.9 MB.
- [ ] Repeat Chromium checks on Batch 4. Verify Gemini model access before any authorized live synthetic test.

See [Batch 4 verification](BATCH4_REPORT.md). All external calls were simulated.

## Batch 2 and 3 checklist

- [x] Verified main at eda89e0 with 54 passing tests. Previous independent Chromium smoke passed on that commit only.
- [x] Library management, retention, input and transaction safeguards
- [x] Retrieval baseline, measured improvements and citation checks
- [x] Full offline regression suite including Node event checks, performance runs and documentation
- [x] Independent desktop and mobile-width Chromium checks completed on 178cdc6

## Verification

62 tests passed with Node available. Synthetic evidence Recall@4 increased from 81.73% to 96.15% on the new evaluation. Five of ten unanswerable questions still retrieved excerpts. The separate Waitress process peaked at 57,336 KiB during the bounded Linux scale check. Browser memory was excluded.

Schema v1 remains compatible. Initialization adds a non-unique content hash index. Existing files, duplicates, chunk boundaries and history survive. External inference remains disabled by default.

For Batch 4, exercise filtering, document inspection, both deletion choices, older history, clipboard, scope changes and confirmation in a disposable browser profile with mock inference. Verify the configured model separately before synthetic live testing.

## Not Yet Verified / Deferred

- Live Gemini Developer API call (intentionally skipped; only mocked HTTP tests run).
- Legacy 2010–2014 laptop hardware testing (benchmarked on WSL2 x86_64 Linux only).
- Deferred features: embeddings/hybrid search, Colab/OpenRouter/OpenAI-compatible/local providers, PDF/DOCX/OCR, Docker, multi-user accounts.

## Resume Commands

```bash
source .venv/bin/activate
python -m pytest -v
python scripts/evaluate.py --compare
python scripts/benchmark.py
python scripts/scale_check.py  # Linux, disposable loopback server
```
