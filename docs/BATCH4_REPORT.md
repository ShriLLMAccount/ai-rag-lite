# Batch 4 engineering verification

Baseline 178cdc6202a2519ee4b27e135a040a51aa1e4faa passed 62 tests. The revised offline suite passed 68 including Node workspace and Settings events. Tests used isolated storage, blocked network connections, synthetic keys and fake transports. No real connectivity test, Gemini call, quota use, schema migration or new dependency.

## Findings and changes

- Provider requests validate output and timeout limits. Status describes capabilities and model. Gemini returns allowlisted numeric usage when present. The mock identifies matching passages and cautions on weak overlap.
- Gemini previously interpolated remote error details and accepted text even with blocked finish reasons. It now rejects interrupted or unsafe output, excludes thought parts, handles multipart answers, suppresses raw transport details and reports validated Retry-After hints without retrying. Tests exercised HTTP 400, 401, 403, 404, 429 and 503, redirects, timeout recovery, malformed and short reads, size bounds and simulated success.
- The synthetic diagnostic requires explicit confirmation and shares the generation lock. Follow-up mode binds one optional prior user question. Fake transport assertions checked the exact system and prompt strings, scope, model drift, modified history, secret exclusion and single use.
- No automatic conflict resolver was added. Prompt instructions require acknowledgment of insufficient evidence and citations for opposing sources. The mock extracts text and cannot adjudicate disagreements.

## Measurements and limits

The repository evaluation retained 91.35% evidence Recall@1, 96.15% Recall@3 and Recall@4, and 0.9615 MRR@4 on 52 answerable questions. Mean retrieval was 0.245 ms, p95 1.031 ms. The separate independent 40-question baseline of 87.5% was not rerun.

The warning compares meaningful normalized query terms with the strongest individual excerpt, after retrieval deduplication. It flags no overlap, a single shared term for a multi-term question, or coverage below one third. This avoids comparing raw BM25 scores across corpora. Five of ten negative questions still returned hits. All five were flagged, as were ten of 52 answerable questions. This is an advisory measured on a small development corpus, not calibrated confidence. Long queries, synonyms and multi-source answers can trigger false alarms.

Standard benchmark on 20 synthetic documents and 30 queries measured 69.46 ms startup, 38.50 ms ingestion, 2.029 ms mean retrieval, 2.272 ms reported p95 and 0.595 ms mock generation. Combined process RSS was 40,402,944 bytes idle and 56,864,768 bytes peak. Browser memory was excluded. The independent 1,000-document server benchmark and Chromium workflows apply to the baseline only.

Before live testing, repeat desktop and mobile browser checks, verify model access and quota, and use synthetic data only. Validate warning precision and follow-up relevance on unseen cases next.
