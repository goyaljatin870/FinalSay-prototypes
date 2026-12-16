# ML Model Documentation — FinalSay

## 1. Pipeline Overview
FinalSay combines three layers so semantic similarity on university boilerplate can never hide altered facts:
1. **Candidate Retrieval (`semantic_model.py` + `retrieval_index.py`)**: `SentenceTransformer` (`sentence-transformers/all-MiniLM-L6-v2` default) encodes notices (head + tail slice up to 5,000 chars for long circulars) with LRU + disk-persisted official embeddings (`_MAX_EMBEDDING_CACHE = 16384`), combined with cached per-institution exact-match + TF-IDF (1–2 gram) retrieval (`retrieval_index.py`) and revision title tie-breaking.
2. **Claim-Level NLI (`semantic_model.py`)**: `CrossEncoder` (`cross-encoder/nli-deberta-v3-small` default) scores up to 8 top cosine-aligned claim pairs (`_MAX_CONTENT_CLAIMS = 128`) into `entailment`, `contradiction`, and `neutral` evidence scores (explicitly labeled as comparative ranking evidence, not calibrated authenticity probabilities).
3. **Structured Factual Verification (`fact_diff.py` & `comparison.py`)**: Extracts and compares:
   - Dates (`15 March 2026`, `15/03/2026`, `2026-03-15`)
   - Monetary fees & percentages (`Rs. 500`, `₹5000`, `INR`, `%`)
   - Examination/event times (`10:00 AM`, `14:30 hrs`)
   - Venues/rooms/halls (`Room B-204`, `Hall C`)
   - Course codes (`CS-301`, `UCS405`), academic years (`2025-26`), semesters (`Semester IV`)
   - Official reference/circular numbers, departments, negations, modality flips (`mandatory` vs `optional`), and status flips (`open` vs `closed`, `postponed` vs `cancelled`)

## 2. Deterministic Fallback (`MockComparisonModel`)
Used in local unit tests and offline mode (`FINALSAY_COMPARISON_MODEL=mock`, blocked in `production`): uses normalized physical body matching, `compare_structured_facts()`, date conflict checks, and negation rules. Verbatim official notices containing cancellation/postponement wording are confirmed rather than falsely flagged as contradictory.

## 3. Confidence Gating & Result Categories
- **Verified (`CONFIRMED`)**: Consistent official match above `confidence_threshold` (`0.20`) with zero factual or header conflicts.
- **Modified / Suspicious (`CONTRADICTED`)**: Factual discrepancy, header mismatch, NLI contradiction, reference mismatch, or suspicious payment/shortened-URL cue against a matched notice.
- **Needs Manual Verification (`NEEDS_MANUAL_VERIFICATION`)**: Confidence below `0.20`, `neutral` NLI output, or listing-only portal record without readable PDF text. Suspicious cues without a matched official conflict are reported as `Requires Manual Verification (Suspicious Cues)`.
- **Unverified (`NOT_FOUND`)**: No relevant official notice in the institution's synced corpus.

## 4. Evaluation Honesty & Benchmarks
- **Corpus Regression (`eval/corpus_regression.py`, `mock` mode, `seed=42`, `split=all`, 200 real notices across 4 institutions, 1,600 altered variants)**: `verbatim_top1_rate = 1.0` (`200/200`), `verbatim_confirmed_rate = 1.0` (`200/200`), `verbatim_contradicted = 0`, `altered_confirmed = 0/1600`, `unrelated_confirmed = 0/40`.
- **Disjoint Holdout Regression (`eval/corpus_regression.py`, `mock` mode, `seed=42`, `split=holdout`, 100 real notices sampled from 1,196 held-out topic/source groups, `group_overlap_count = 0`, 800 altered variants)**: `verbatim_top1_rate = 1.0` (`100/100`), `verbatim_confirmed_rate = 1.0` (`100/100`), `verbatim_contradicted = 0`, `altered_confirmed = 0/800`, `unrelated_confirmed = 0/20`.
- **Prototype Synthetic Benchmark (`eval/harness.py`)**: On the synthetic fixture set, mock temporal-split metrics are low (`precision ~0.029`, `recall ~0.143`, `F1 ~0.048` due to sparse temporal overlap in mock mode), institution-split `F1 ~0.739`, and `kappa ~0.625` comes from generated annotations rather than human annotators.
