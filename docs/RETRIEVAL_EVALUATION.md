# Synthetic retrieval evaluation

Run `python scripts/evaluate.py --compare` from the repository root. It creates a disposable SQLite database and runs local retrieval only. The comparison also builds two temporary FTS5 indexes. The normal application uses neither.

## Protocol

The script defines 18 two-fact bulletins, three simulated legacy copies of one bulletin and 62 questions. Short 128-character chunks with 16 characters of target overlap exercise boundaries on compact examples. The production default is 1,200/150. This is a new dataset and cannot establish a change from the earlier 45-question evaluation.

The 52 answerable questions have fixed document IDs and literal answer anchors defined before baseline scoring. A hit earns document credit for the expected bulletin, and evidence credit only if its excerpt contains the corresponding anchor. Identical legacy copies count as the same bulletin. Wrong premises require evidence correcting the premise. For comparisons and conflicts, recall is the fraction of required labels found per question, averaged across questions. MRR@4 averages the reciprocal rank of the first relevant hit, with zero for no hit. The ten unanswerable questions are scored separately by the fraction returning any hit. An irrelevant hit is a risk indicator, independent of whether a model would abstain.

To reproduce the baseline, run this same script without `--compare` against the application files from eda89e0 in a disposable copy. The original run followed the management changes and preceded changes to tokenization, normalization, ranking and chunking.

## Results

| Level | Recall@1 | Recall@3 | Recall@4 | MRR@4 |
| --- | ---: | ---: | ---: | ---: |
| Baseline document | 75.96% | 83.65% | 83.65% | 0.8237 |
| Revised document | 91.35% | 96.15% | 96.15% | 0.9615 |
| Baseline evidence | 75.96% | 81.73% | 81.73% | 0.8173 |
| Revised evidence | 91.35% | 96.15% | 96.15% | 0.9615 |

| Evidence category | Questions | Baseline Recall@4 | Revised Recall@4 |
| --- | ---: | ---: | ---: |
| Exact, numeric, technical, similar names | 24 | 100% | 100% |
| Multiple documents | 3 | 100% | 100% |
| Conflicts | 2 | 75% | 100% |
| Legacy duplicates | 2 | 100% | 100% |
| Paraphrases | 9 | 44.44% | 77.78% |
| Long questions | 4 | 25% | 100% |
| Unicode | 4 | 75% | 100% |
| Incorrect assumptions | 4 | 100% | 100% |

Unanswerable hits remained **5/10**. Mean retrieval rose from 0.143 to 0.244 ms and p95 from 0.548 to 1.034 ms in these runs. Each timing covers retrieval only, one pass per query, on a small warm local database.

## Decisions and limits

- Keep NFC normalization and BOM removal for new uploads, word-aware overlap, exact offsets, stop-word suppression, first and last query terms, simple English singular/plural variants and exact evidence suppression. These results measure the combination. No per-change causal attribution is implied.
- Alternate indexes using Porter stemming or document titles weighted twice as strongly as body terms each returned irrelevant hits for 6/10 negatives with no Recall@4 gain. Title weighting also lowered evidence Recall@3 to 95.19%. Keep the existing index. Neither experiment justifies rebuilding stored documents.
- Different excerpts from the same document can still rank together. A hard diversity quota could hide complementary facts. Exact copies and identical excerpts no longer fill the evidence slots.
- A middle term in a long question can still be omitted. Simple suffix changes can broaden unrelated matches. Lexical search misses some paraphrases. The same corpus guided development and evaluation, so these figures do not predict results on unseen documents. Inspect excerpts before generating an answer.
