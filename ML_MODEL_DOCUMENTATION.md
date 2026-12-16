# ML Model Documentation — FinalSay

## 1. Pipeline Overview
FinalSay combines three layers so semantic similarity on university boilerplate can never hide altered facts:
1. **Candidate Retrieval (`semantic_model.py`)**: `SentenceTransformer` (`BAAI/bge-small-en-v1.5` default) encodes notices (head + tail slice up to 5,000 chars for long circulars) with LRU-cached official embeddings (`_MAX_EMBEDDING_CACHE = 16384`), combined with Unicode lexical Jaccard rank and exact/revision title matching.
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
- **Verified (`CONFIRMED`)**: Consistent official match above `confidence_threshold` (`0.60`) with zero factual conflicts.
- **Modified / Suspicious (`CONTRADICTED`)**: Factual discrepancy, NLI contradiction, reference mismatch, or suspicious payment/shortened-URL cue.
- **Needs Manual Verification (`NEEDS_MANUAL_VERIFICATION`)**: Confidence below `0.60`, `neutral` NLI output, or listing-only portal record without readable PDF text.
- **Unverified (`NOT_FOUND`)**: No relevant official notice in the institution's synced corpus.
