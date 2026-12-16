# FinalSay Fix Progress (`fix/finalsay-continuous-verification`)

Branch `fix/finalsay-continuous-verification` branched at `0eb2b9e9d15b18d7fc8a3482dd2599be831d8b79` (one commit ahead of `main` @ `24ec1dc8bee6dd1a9d9518d2c831a65aa7a57087`).
Note: Continuous remediation mode superseded the stop-after-phase instruction in `AUDIT_PLAN.md`.

## Round Two Independent Regression Checks (35 Total: 34 Backend + 1 Frontend)
- `backend/finalsay/tests/test_finalsay_recheck.py` (14 cases) + `backend/finalsay/tests/test_finalsay_followup.py` (20 cases):
  - **Round Two Baseline (before edits)**: **`20 passed, 14 failed`** (`test_finalsay_recheck.py`: `14 passed`; `test_finalsay_followup.py`: `6 passed, 14 failed` — `C01–C03`, `C06`, `C08–C09`, `C11–C16`, `C19–C20`).
  - **After Round Two Fixes**: **`34 passed, 0 failed`** (`test_finalsay_recheck.py` `14/14` + `test_finalsay_followup.py` `20/20`).
- `apps/web/src/api/retryDeadline.test.ts` (1 case):
  - **Round Two Baseline & Final**: **`1 passed, 0 failed`** (`<= 25,000 ms`).

## Final Verification Totals (on `fix/finalsay-continuous-verification`)
- Backend `pytest finalsay/tests -q -o addopts=`: **`424 passed, 0 failed`** (`408.83s`, `1` Starlette httpx2 deprecation warning; resolved 260+ `InsecureKeyLengthWarning` warnings by using a 32+ byte test JWT key in `conftest.py`).
- Backend `compileall -q finalsay` & `pip check`: **PASS** (exit `0`, `No broken requirements found.`).
- `corpus_regression` (`mock`, `--seed 42 --split all --per-institution 50`): **`200/200` top-1, `200/200` verbatim confirmed, `0` contradicted, `0/1600` altered confirmed, `0/40` unrelated confirmed, `0` empty mutations**.
- `corpus_regression` (`mock`, `--seed 42 --split holdout --per-institution 25`, 1,196 holdout topic/source groups, `group_overlap_count=0`): **`100/100` top-1, `100/100` verbatim confirmed, `0` contradicted, `0/800` altered confirmed, `0/20` unrelated confirmed**.
- Frontend `vitest run`: **`21 passed, 0 failed`** (`5` files, `0` `act(...)` warnings).
- Frontend TypeScript (`npx tsc -b`) & hosted builds (`/` for Azure SWA and `/FinalSay-prototypes/` for GitHub Pages): **PASS** (`2.50s` / `2.60s`).
- Frontend `playwright test`: **`6 passed, 0 failed`** (`Chromium`, including Appendix D `/reviewer/case/:id` resolve + persisted queue + student reload + `@media print` + dedicated `issuer@e2e.local` publish -> student feed + 360px mobile accessibility).
- Workflow YAML syntax validation (`PyYAML` across all 4 `.github/workflows/*.yml`): **PASS** (`scheduled-poll.yml` YAML indentation defect fixed via `scripts/check-cron-poll-response.py`).
- Dependency audits: `pip-audit --local` **`0` vulnerabilities** (after upgrading `pip` to `26.3.1`), `npm audit --omit=dev` **`0` vulnerabilities** (`npm audit` reports `10` dev/build-only advisories in `vite`/`esbuild`/`vitest`/`tinypool`/`workbox-build`/`glob`/`minimatch` requiring major `--force` jumps).
- Blocked locally: Docker Desktop Linux daemon (`npipe:////./pipe/dockerDesktopLinuxEngine` not running on host — CI validates `Dockerfile` + PostgreSQL container startup in `azure-deploy.yml`), Foundry `forge` CLI (`forge` not installed locally), and live transformer weights in `.venv` (`SemanticComparisonModel` tested via deterministic unit stubs locally; container image bundles `requirements-ml.txt` when `INSTALL_ML=true`).
- Live hosted state (read-only probe of `main` @ `24ec1dc`): initial cold-start `/health` timed out at 30s (`scripts/smoke-test-deployments.py` updated with bounded retry backoff); retry probe **PASSED** (`200` on both UIs, CORS preflight `200`, `/health*`, `/auth/capabilities`). Live Azure Container App currently still serves commit `24ec1dc` in `mock` mode with `email_delivery_configured: false` until operator merges and deploys.

## Task Ledger

| Task ID | Description | Status | Files Changed | Test Evidence | Open Questions |
| :--- | :--- | :--- | :--- | :--- | :--- |
| R2-1A | Fix `C01–C18` clause/scope/actor/temporal/event-boundary/omission & equivalence handling without false `CONFIRMED` or false `CONTRADICTED` | Done | `backend/finalsay/services/fact_diff.py`, `backend/finalsay/services/comparison.py` | `33/33` on `test_finalsay_recheck.py` + `C01–C19`; unseen-topic `test_verification_invariants.py` passed | None |
| R2-1B | Fix `C19` title/metadata index cache key & `C20` immutable `RelationEdge` snapshot (`candidate_sha256`, `extraction_sha256`, `detected_differences_json`) + migration + drift detection | Done | `backend/finalsay/services/retrieval_index.py`, `backend/finalsay/models.py`, `backend/finalsay/migrations.py`, `backend/finalsay/services/comparison.py`, `backend/finalsay/api/comparison.py` | `34/34` on `test_finalsay_recheck.py` + `test_finalsay_followup.py`; `test_migrations.py` & legacy edge invariant test passed | None |
| R2-1C | Add disjoint topic/source group split (`--split holdout`), non-zero CLI gate exits, empty-mutation & semantic-fallback checks in `corpus_regression.py` | Done | `backend/finalsay/eval/corpus_regression.py`, `backend/finalsay/tests/test_verification_invariants.py` | Full (`200/200`, `0/1600`) & Holdout (`100/100`, `0/800`, `group_overlap_count=0`) passed | None |
| R2-2 | Fix `.github/workflows/scheduled-poll.yml` YAML syntax error via `scripts/check-cron-poll-response.py`, expose `last_success_at` on cron JSON, harden `smoke-test-deployments.py` retries, expand client & deployment tests | Done | `.github/workflows/scheduled-poll.yml`, `scripts/check-cron-poll-response.py`, `backend/finalsay/services/scrape_runtime.py`, `scripts/smoke-test-deployments.py`, `backend/finalsay/tests/test_phase2_deployment.py`, `apps/web/src/api/client.test.ts` | All 4 workflow YAMLs valid; `8/8` `test_phase2_deployment.py`; `21/21` Vitest | None |
| R2-3/4 | Upgrade `pip>=26.2` in `Dockerfile`, CI, and `.venv`; fix 11-byte test JWT key warning in `conftest.py` and React `act()` warnings in `ProtectedRoute.test.tsx`; add multi-batch CSV (`0/1/1005`) & `token_version` revocation tests | Done | `Dockerfile`, `.github/workflows/verify.yml`, `backend/finalsay/tests/conftest.py`, `apps/web/src/components/ProtectedRoute.test.tsx`, `backend/finalsay/tests/test_security_audit.py` | `pip-audit --local` `0` vulns; `npm audit --omit=dev` `0` vulns; pytest warnings dropped `266 -> 1` | None |
| R2-5 | Fix Appendix D `/reviewer/case/:id` bug in `e2e/workflows.spec.ts`, add seeded E2E reviewer & issuer actors, verify resolved queue removal, student reload + print media, dedicated issuer publish -> student feed, and 360px/keyboard checks | Done | `backend/finalsay/tests/e2e_server.py`, `apps/web/e2e/workflows.spec.ts` | `6/6` Playwright Chromium E2E passed (`29.2s`) | Docker daemon offline on host; `forge` not installed locally |
| R2-6 | Reconcile all counts, disjoint evaluation reporting, and live status disclosures across documentation | Done | `FIX_PROGRESS.md`, `FINAL_TEST_REPORT.md`, `RELEASE_CHECKLIST.md`, `ML_MODEL_DOCUMENTATION.md`, `AUDIT_AND_FIX_REPORT.md` | Matched against observed test/CLI outputs | None |
