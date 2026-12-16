# FinalSay End-to-End Audit and Fix Report

**Audit Date:** 2026-12-16  
**Baseline Commit:** `102f4f0` (`main` / `final-hardening`)  
**Remediation Branch:** `remediation-audit`

## Live System Audit Evidence (2026-12-16)
- `GET https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api/health` -> `200` `{"status":"ok"}`
- `GET .../api/health/ready` -> `200` `{"status":"ok"}`
- `GET .../api/health/ml` -> `200` `{"status":"ok","model":"mock","loaded":false,"available":true}`
- `GET .../api/health/details` -> `200` `{"environment":"development","model":"mock","ocr_tesseract_available":"/usr/bin/tesseract","anchor_mode":"local"}`
- `OPTIONS .../api/auth/login`:
  - `https://lemon-grass-09a9c0e00.4.azurestaticapps.net` -> `200` (`Access-Control-Allow-Origin` echoed)
  - `https://goyaljatin870.github.io` -> `200` (`Access-Control-Allow-Origin` echoed)
  - `http://127.0.0.1:5173` -> `400` (blocked by production CORS allowlist, expected)
- `GET https://lemon-grass-09a9c0e00.4.azurestaticapps.net/login` -> `200` (`718` bytes)
- `GET https://goyaljatin870.github.io/FinalSay-prototypes/login` -> `200` (`798` bytes)

---

## Issue & Fix Summary

| Severity | Finding | Fix Applied | Files Modified / Created | Status |
| :--- | :--- | :--- | :--- | :--- |
| P0 | Live Container App running in `development`/`mock` & no release identity | Added `RELEASE_SHA` build-arg -> `FINALSAY_RELEASE_SHA`, `scripts/verify-deploy-gate.py`, and CI gate | `Dockerfile`, `scripts/verify-deploy-gate.py`, `.github/workflows/azure-deploy.yml` | Code fixed; Azure Portal env update listed below |
| P0 | `/api/health/details` leaked `/usr/bin/tesseract` path & was open in prod | Replaced with boolean `ocr_available`, typed `Health` schemas, and admin auth gate in `production` | `backend/finalsay/main.py`, `backend/finalsay/models_iface/semantic_model.py` | Implemented & tested |
| P1 | `computeDiffTokens` used unordered `Set` (missed swaps/repeats) | Replaced with bounded order-preserving LCS diff (`computeBoundedSequenceDiff`) + `<del>`/`<ins>` + 4k toggle | `apps/web/src/utils/textDiff.ts`, `apps/web/src/pages/student/ResultPage.tsx` | Implemented & tested |
| P1 | Unscoped `resultCache` & silent stale fallback | Scoped by `userId`, 10m TTL, stripped bulky text, never falls back on 401/403/404, explicit stale banner + Retry | `apps/web/src/api/resultCache.ts`, `apps/web/src/pages/student/ResultPage.tsx` | Implemented & tested |
| P1 | `PARTIALLY_SUPPORTED` mapped to green "Likely genuine" & no stale-match warning | Mapped `PARTIALLY_SUPPORTED` to `Unverified`; added `candidate_is_current`/`admin_status`/`source_state` warning banner | `backend/finalsay/services/comparison.py`, `backend/finalsay/schemas.py`, `backend/finalsay/api/comparison.py` | Implemented & tested |
| P1 | `client.ts` had 315s retry budget & un-deduplicated warmup | Replaced with 25s shared deadline, abortable backoff, deduplicated `warmBackend()`, cross-tab `storage` sign-out | `apps/web/src/api/client.ts`, `apps/web/src/auth/AuthContext.tsx` | Implemented & tested |
| P1 | `forgot_password` invalidated prior token before SMTP delivery | Send email first when SMTP is configured; preserve prior usable token on delivery failure | `backend/finalsay/api/auth.py` | Implemented & tested |
| P1 | `ScrapeScheduleState` lacked `last_success_at` distinct from `last_completed_at` | Added `last_success_at` column + migration + `ScrapeScheduleOut` | `backend/finalsay/models.py`, `backend/finalsay/migrations.py`, `backend/finalsay/services/scrape_runtime.py` | Implemented & tested |
| P2 | Silent 2,000-row CSV export cutoff & ignored UI sort | Streaming batched CSV export without 2,000 cap, shared sort (`newest`/`oldest`/`title_asc`) | `backend/finalsay/api/admin_notices.py`, `apps/web/src/pages/admin/NoticesPage.tsx` | Implemented & tested |
| P2 | Student feed month/undated counts ignored `q` search filter | Applied `q` filter before grouping `date_rows` | `backend/finalsay/api/notices.py` | Implemented & tested |
| P3 | `SAWarning` on `ix_user_email_lower` reflection in `test_performance_scalability.py` | Dialect-safe `sqlite_master` / `pg_indexes` lookup | `backend/finalsay/tests/test_performance_scalability.py` | Fixed & verified |

---

## Manual Azure Portal / Operator Actions Required
To switch the live Azure Container App (`finalsay-backend` in `finalsay-rg`) from `development`/`mock` to `production`/`semantic`:
1. Ensure Container App secrets/env vars include a valid 32+ char `FINALSAY_JWT_SECRET`, PostgreSQL `FINALSAY_DATABASE_URL` (`postgresql+psycopg2://...`), `FINALSAY_CORS_ORIGINS=https://lemon-grass-09a9c0e00.4.azurestaticapps.net,https://goyaljatin870.github.io`, `FINALSAY_PUBLIC_APP_URL=https://lemon-grass-09a9c0e00.4.azurestaticapps.net`, and `FINALSAY_SCRAPE_INTERVAL_SECONDS=3600`.
2. Update `FINALSAY_ENVIRONMENT=production` and `FINALSAY_COMPARISON_MODEL=semantic` on `finalsay-backend` in Azure Portal (or `az containerapp update -n finalsay-backend -g finalsay-rg --set-env-vars FINALSAY_ENVIRONMENT=production FINALSAY_COMPARISON_MODEL=semantic`).
3. Optionally set GitHub Actions variable `FINALSAY_REQUIRE_SEMANTIC=true` once step 2 is complete so `verify-deploy-gate.py` enforces `--require-semantic` on every deploy.

---

## Round Two Remediation Update (`fix/finalsay-continuous-verification`)
- Resolved all 14 remaining verification follow-up failures (`test_finalsay_followup.py` + `test_finalsay_recheck.py`: **34 passed, 0 failed**; plus **1/1** `retryDeadline.test.ts`).
- Fixed title/metadata retrieval cache key (`services/retrieval_index.py`) and added immutable snapshot columns (`candidate_sha256`, `extraction_sha256`, `detected_differences_json`) on `RelationEdge` with post-verification source-drift detection.
- Added disjoint topic/source partition evaluation (`--split holdout` in `eval/corpus_regression.py`) and strict non-zero exit gates.
- Fixed `.github/workflows/scheduled-poll.yml` YAML indentation defect using `scripts/check-cron-poll-response.py` and added bounded retry handling in `scripts/smoke-test-deployments.py` (observed initial 30s cold-start timeout before passing `200` on retry).
- Fixed Appendix D browser E2E bug (`/reviewer/case/:id` route, `POST /api/reviewer/cases/:id/resolve` assertion, persisted queue + student reload update, `@media print`, and dedicated `issuer@e2e.local` publish -> student feed).
- Final verified suite totals (Round Two): **424/424** backend `pytest`, **21/21** Vitest, **6/6** Playwright E2E, `0` `pip-audit` vulnerabilities, `0` `npm audit --omit=dev` vulnerabilities (`10` dev-only npm advisories remain in build/test tools).

---

## Round Three Remediation Update (`fix/finalsay-continuous-verification`)
- **64 / 64 Independent Acceptance Checks Passed** (`63/63` Python across `test_finalsay_recheck.py`, `test_finalsay_followup.py`, `test_shuttle.py`, `test_semantic_integrity.py`, `test_runtime_checks.py` + `1/1` frontend `retryDeadline.test.ts`; up from `48 passed, 16 failed` Round Three baseline). Full mapping recorded in `regression-64-results.csv`.
- Fixed unambiguous time normalization (`noon`/`midnight`/12h/24h, ambiguous bare `08:00` left unresolved, invalid values rejected) and aligned-clause time binding (`D03/D16/D17`), expanded venue/route sequence order (`D01/D02/D13`), free/paid (`D04/D21`), banned/disallowed (`D05`), actor roles (`D07`), omitted statement & added reservation guards (`D12/D14`).
- Added `candidate_text_snapshot`, `evidence_status` (`current`/`changed`/`unavailable`/`unknown`), `historical_official_text`, and prominent alert/snapshot separation in `ResultPage.tsx` (`C20` UI/print).
- Separated `model_requested` vs `model_used` vs `semantic-unavailable` and shortcut counts (`E01`); enforced semantic preflight and union-find partitioning across content hash, source key, and title family (`PYTHONHASHSEED=1/2` identical checksum `3f445487734ba555`).
- Enforced strict freshness bounds (`--max-age-seconds 5400`) in `check-cron-poll-response.py` + `scheduled-poll.yml` (`F01–F06`), `schema_version=2` + `inference_verified` canary in `/api/health/ml` & `verify-deploy-gate.py` (`F07`), and 4-state `ResetPasswordPage.tsx` capability guarding.
- Added `httpx2` to `requirements-dev.txt`, eliminating Starlette deprecation warnings (`457 passed, 0 failed, 0 warnings`; `24` Vitest; `6` Playwright E2E).
