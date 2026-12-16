# FinalSay Fix Progress (`fix/audit-dec-2026`)

Branch created from `main` @ `6cf0901521de671f0df4e2c671dc1accc55a03bf` (matches `origin/main`).

## Baseline (Pre-Phase 1)
- `pytest finalsay/tests -q -o addopts=''`: `364 passed, 1 warning in 383.93s`
- `npm ci`: `436 packages` installed
- `npm run test:unit`: `12 passed (12)` across 3 files
- `npm run build`: succeeded (`3.13s`, PWA precache `33` entries)
- `npm run test:e2e`: `3 passed (25.2s)`
- `npm audit`: `13 vulnerabilities (9 moderate, 2 high, 2 critical)`
- `pip-audit`: not installed in `.venv` (`No module named pip_audit`)

## Task Ledger

| Task ID | Description | Status | Files Changed | Test Evidence | Open Questions |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1.1 | Stop stripping student submission headers; compare headers structurally; block `CONFIRMED` on changed/added headers | Done | `backend/finalsay/services/fact_diff.py`, `backend/finalsay/models_iface/comparison_model.py`, `backend/finalsay/services/comparison.py`, `backend/finalsay/api/comparison.py`, `backend/finalsay/tests/test_comparison.py`, `backend/finalsay/tests/test_phase1_verification_correctness.py` | `test_forged_headers_block_confirmed_and_report_differences` passed; 2 legacy header-date-ignoring tests in `test_comparison.py` updated to assert Phase 1.1 behavior | None |
| 1.2 | Exact-match normalization + TF-IDF (1–2 gram) hybrid retrieval + per-institution cached index invalidated on ingestion/admin/issuer mutations + safe `_revision_first` tie-breaker | Done | `backend/finalsay/services/retrieval_index.py`, `backend/finalsay/services/comparison.py`, `backend/finalsay/services/ingestion.py`, `backend/finalsay/api/admin_notices.py` | `200/200` (`1.0`) top-1 retrieval in `corpus_regression.py`; `test_student_old_notice_finds_revised_notice_published_at_new_url` passed | None |
| 1.3 | Fix altered-header bypass + diagnose and fix verbatim-copy contradictions (`best_raw_full_norm` / `best_supp_norm` + skipping redundant structured-diff/schedule-conflict when `is_verbatim_match` is True) | Done | `backend/finalsay/services/comparison.py`, `backend/finalsay/services/fact_diff.py` | `200/200` (`1.0`) verbatim confirmed, `0` verbatim contradicted, `0/1000` altered confirmed in `corpus_regression.py` | None |
| 1.4 | Create seeded 200-notice `eval/corpus_regression.py` across all 4 institutions + CI subset test | Done | `backend/finalsay/eval/corpus_regression.py`, `backend/finalsay/eval/corpus_regression_results.json`, `backend/finalsay/tests/test_phase1_verification_correctness.py` | Full 200-notice mock benchmark passed (`verbatim_top1_rate=1.0`, `verbatim_confirmed_rate=1.0`, `verbatim_contradicted=0`, `altered_confirmed=0/1000`, `unrelated_confirmed=0/40`); `test_ci_corpus_regression_subset` passed | Semantic mode skipped locally (`SemanticModelUnavailable`: ML model weights not downloaded) |
| 1.5 | Say "conflict" only when a specific conflicting fact from a matched official notice is shown; list scam cues separately | Done | `backend/finalsay/services/comparison.py`, `backend/finalsay/models_iface/comparison_model.py`, `backend/finalsay/tests/test_phase1_verification_correctness.py`, `backend/finalsay/tests/test_security_audit.py`, `backend/finalsay/tests/test_verification_engine_and_db.py` | `test_uncertain_rain_notice_does_not_claim_conflict` passed; 2 legacy `verification_status` assertions in `test_security_audit.py` and `test_verification_engine_and_db.py` updated to `"Requires Manual Verification (Suspicious Cues)"` | None |

## Phase 1 Post-Fix Verification (Reopened & Completed)
- `python -m compileall -q finalsay`: exited `0`
- `pytest finalsay/tests -q -o addopts=''`: `370 passed, 1 warning in 380.10s`
- `python -m finalsay.eval.corpus_regression --per-institution 50 --seed 42 --model mock`: exited `0` (`elapsed_seconds: 547.84`, `verbatim_top1_rate: 1.0`, `verbatim_confirmed_rate: 1.0`, `verbatim_contradicted: 0`, `altered_confirmed: 0/1600`, `unrelated_confirmed: 0/40`)
- Reopened Phase 1 items verified:
  - Fixed sentence-level false confirmations (added fees/times/course codes/terms when official had none, single-digit edits, expanded status/modality/scope flips, added policy clauses, added non-redacted contacts/URLs, 2-token clause splitting, and `p_money` empty-set bug).
  - Fixed attachment cache invalidation (`retrieval_index.py` hashes supplement content SHA-256; `document_extraction_backfill.py` calls `invalidate_institution_index`).
  - Verified fresh, persisted, and reviewed result consistency (`api/comparison.py`, `api/reviewer.py`, `test_fresh_persisted_and_reviewed_results_consistent`).
  - Tested `MockComparisonModel` and `SemanticComparisonModel` (deterministic NLI/encoder stub) independently across all 8 sentence-level change classes (`test_eight_sentence_level_changes_blocked_by_mock_and_semantic_independently`).
