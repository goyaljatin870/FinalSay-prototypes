# FinalSay Fix Progress (`fix/audit-dec-2026` -> `fix/finalsay-continuous-verification`)

Branch `fix/finalsay-continuous-verification` created from `main` @ `24ec1dc8bee6dd1a9d9518d2c831a65aa7a57087`.
Note: Continuous remediation mode superseded the stop-after-phase instruction in `AUDIT_PLAN.md`.

## Independent Acceptance Tests (Before vs After on `fix/finalsay-continuous-verification`)
- `backend/finalsay/tests/test_finalsay_recheck.py` (14 cases):
  - **Before (`24ec1dc`)**: `5 passed, 9 failed` (false `CONFIRMED` on `attendance_scope`, `digital_card`, `id_substitution`, `permission_slip`, `campus`, `arrival_rule`, `audience`, `extra_document`; `last_success_at=None` on `test_scheduled_success_records_freshness`).
  - **After (`fact_diff.py` + `scrape_runtime.py`)**: **`14 passed, 0 failed`** (`4.78s`).
- `apps/web/src/api/retryDeadline.test.ts` (1 case):
  - **Before (`24ec1dc`)**: `1 failed` (`[20000,24000]: expected 45000 <= 25000`).
  - **After (`apps/web/src/api/client.ts`)**: **`1 passed, 0 failed`** (`<= 25,000 ms`).

## Final Verification Totals (on `fix/finalsay-continuous-verification`)
- Backend `pytest finalsay/tests -q -o addopts= --durations=15`: **`395 passed, 0 failed`** (`425.14s`, `266` warnings).
- Backend `compileall -q finalsay` & `pip check`: **PASS** (exit `0`).
- `corpus_regression` (`mock`, seed 42, 200 notices / 1,600 altered / 40 unrelated): **`200/200` top-1, `200/200` verbatim confirmed, `0` contradicted, `0/1600` altered confirmed, `0/40` unrelated confirmed** (`482.77s`).
- `corpus_regression` (`mock`, seed 99 held-out, 200 notices / 1,600 altered / 40 unrelated): **`200/200` top-1, `200/200` verbatim confirmed, `0` contradicted, `0/1600` altered confirmed, `0/40` unrelated confirmed** (`518.41s`).
- Frontend `vitest run`: **`18 passed, 0 failed`** (`5` files, `5.42s`).
- Frontend `playwright test`: **`5 passed, 0 failed`**.
- Hosted builds (`/` for Azure SWA and `/FinalSay-prototypes/` for GitHub Pages): **PASS** (`3.07s` / `2.60s`).
- Dependency audits: `pip-audit` **`0` vulnerabilities**, `npm audit --omit=dev` **`0` vulnerabilities**.
- Blocked / CI-only locally: `forge test` (`forge` not installed locally), live `SemanticComparisonModel` weights (`torch`/`sentence_transformers` not in local `.venv`), and Docker + PostgreSQL `pg_smoke` (not run locally).
- Live hosted state (`24ec1dc`): `scripts/smoke-test-deployments.py` passed (`200` on both UIs, CORS, `/health*`, `/auth/capabilities`), while `scripts/verify-deploy-gate.py --require-semantic` failed because Azure Container App `finalsay-backend` currently has `FINALSAY_COMPARISON_MODEL=mock` in Azure env vars.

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

| 2.1–2.6 | Phase 2: Bicep blob/SMTP config, disk-persisted semantic embeddings & warmup, `last_successful_sync_at` & stale warning, 60s submit / 45s adapter retry budget, gated Pages CI & `scripts/smoke-test-deployments.py` | Done | `infra/azure/main.bicep`, `backend/finalsay/models_iface/semantic_model.py`, `backend/finalsay/main.py`, `backend/finalsay/api/auth.py`, `backend/finalsay/schemas.py`, `backend/finalsay/api/institutions.py`, `backend/finalsay/adapters/live.py`, `apps/web/src/api/*`, `apps/web/src/pages/*`, `.github/workflows/deploy-pages.yml`, `scripts/smoke-test-deployments.py`, `backend/finalsay/tests/test_phase2_deployment.py` | `66 passed` (`test_phase2_deployment.py`, `test_live_adapters.py`, `test_security_and_azure.py`); `npm run build` passed | None |
| 3.1–3.3 | Phase 3: Migrate `python-jose`+`passlib` to `PyJWT`+direct `bcrypt` (constant-time timing guard), upgrade `react-router-dom` to 7.x, CI `pip-audit`+`npm audit`, fix logout redirect state | Done | `backend/finalsay/auth.py`, `backend/requirements.txt`, `backend/finalsay/tests/test_security_audit.py`, `backend/finalsay/tests/test_phase3_auth_and_deps.py`, `.github/workflows/verify.yml`, `apps/web/package.json`, `apps/web/package-lock.json`, `apps/web/src/components/NavBar.tsx`, `apps/web/src/components/ProtectedRoute.tsx`, `apps/web/src/auth/AuthContext.tsx`, `apps/web/src/pages/LoginPage.tsx` | `pip-audit` `0` vulnerabilities; `npm audit --omit=dev` `0` vulnerabilities; `16 passed` (`test_phase3_auth_and_deps.py`, `test_security_audit.py`, `test_security_and_azure.py`) | None |
| 4.1–4.3 | Phase 4: Remove dead conditional in `alerts.py`, allow dotted filenames (`Dr.Sh.Sharma notice.pdf`) while blocking executable extensions, `.gitattributes` LF normalization | Done | `backend/finalsay/api/alerts.py`, `backend/finalsay/api/ingestion.py`, `.gitattributes`, `backend/finalsay/tests/test_phase4_code_quality.py` | `15 passed` (`test_phase4_code_quality.py`, `test_alerts.py`) | None |
| 5.1–5.5 | Phase 5: Add `ProtectedRoute` component tests + Playwright E2E for reviewer queue, issuer route protection, password recovery UI, altered notice verdict, and 360px mobile accessibility | Done | `apps/web/src/components/ProtectedRoute.test.tsx`, `apps/web/e2e/workflows.spec.ts` | `17` Vitest unit tests passed; `5` Playwright E2E tests passed | Foundry `forge` not installed locally; Docker daemon not started locally |
| 6.1–6.3 | Phase 6: Align `DATABASE_DESIGN.md`, `ML_MODEL_DOCUMENTATION.md`, `REQUIREMENTS_TRACEABILITY_MATRIX.md`, `SECURITY_AND_PRIVACY.md`, `SOFTWARE_REQUIREMENTS_SPECIFICATION.md`, `SYSTEM_ARCHITECTURE.md`, `VIVA_QUESTIONS.md`, and `FINAL_TEST_REPORT.md` with actual code & honest metrics | Done | `DATABASE_DESIGN.md`, `ML_MODEL_DOCUMENTATION.md`, `REQUIREMENTS_TRACEABILITY_MATRIX.md`, `SECURITY_AND_PRIVACY.md`, `SOFTWARE_REQUIREMENTS_SPECIFICATION.md`, `SYSTEM_ARCHITECTURE.md`, `VIVA_QUESTIONS.md`, `FINAL_TEST_REPORT.md` | Verified via `Select-String` & final full-suite run | None |

## Phase 1 Post-Fix Verification (Reopened & Completed)
- `python -m compileall -q finalsay`: exited `0`
- `pytest finalsay/tests -q -o addopts=''`: `370 passed, 1 warning in 380.10s`
- `python -m finalsay.eval.corpus_regression --per-institution 50 --seed 42 --model mock`: exited `0` (`elapsed_seconds: 547.84`, `verbatim_top1_rate: 1.0`, `verbatim_confirmed_rate: 1.0`, `verbatim_contradicted: 0`, `altered_confirmed: 0/1600`, `unrelated_confirmed: 0/40`)
- Reopened Phase 1 items verified:
  - Fixed sentence-level false confirmations (added fees/times/course codes/terms when official had none, single-digit edits, expanded status/modality/scope flips, added policy clauses, added non-redacted contacts/URLs, 2-token clause splitting, and `p_money` empty-set bug).
  - Fixed attachment cache invalidation (`retrieval_index.py` hashes supplement content SHA-256; `document_extraction_backfill.py` calls `invalidate_institution_index`).
  - Verified fresh, persisted, and reviewed result consistency (`api/comparison.py`, `api/reviewer.py`, `test_fresh_persisted_and_reviewed_results_consistent`).
  - Tested `MockComparisonModel` and `SemanticComparisonModel` (deterministic NLI/encoder stub) independently across all 8 sentence-level change classes (`test_eight_sentence_level_changes_blocked_by_mock_and_semantic_independently`).
