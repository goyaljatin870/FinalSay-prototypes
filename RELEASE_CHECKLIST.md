# FinalSay Production Release Checklist (Microsoft Azure)

**Branch Reviewed:** `fix/finalsay-continuous-verification` (for promotion to `main`)
**Production Host:** Microsoft Azure ONLY (Azure Static Web Apps + Azure Container Apps)
**Zero Render Policy:** Verified (no Render workflows, URLs, or `render.yaml` configs exist)

---

## 1. Automated Verification Gates

| Gate | Status | Evidence |
|---|---|---|
| Independent 64 Acceptance Checks (`A01–A14`, `B01`, `C01–C20`, `D01–D21`, `E01`, `F01–F07`) | **PASS** | **64 / 64 passed** (`63/63` backend + `1/1` frontend `retryDeadline.test.ts`, `0` skipped, `0` warnings); detailed table in `regression-64-results.csv` |
| Backend bytecode compilation (`compileall -q finalsay`), `pip check` & full suite | **PASS** | **457 / 457 passed** (`0` failed, `0` skipped, `0` warnings) |
| Corpus regression (`mock`: `all`, `dev`, `holdout` + `PYTHONHASHSEED=1/2` determinism) | **PASS** | `all` (`199/200` top-1, `0/1600` altered); `dev` (`100/100` top-1, `0/800` altered); `holdout` (`99/100` top-1, `0/800` altered, `group_overlap_count=0`, `dev_x_holdout=0`, identical checksum `3f445487734ba555`) |
| Offline semantic negative integrity gate (`E01` & `--model semantic`) | **PASS (rejected missing weights)** | Exited `1` reporting `semantic_preflight_ok=false`, `74` ranking failures, `66` NLI failures, `0` real NLI classifications |
| Frontend Vitest, TypeScript, Hosted Builds (`/` & `/FinalSay-prototypes/`) & Playwright E2E | **PASS** | `24 / 24` Vitest (`6` files), `6 / 6` Playwright Chromium E2E (`28.4s`), both hosted builds verified (`404.html`, `sw.js`, embedded API origin) |
| GitHub Actions workflow syntax & strict cron/deploy validators | **PASS** | `4/4` workflow YAMLs valid; `check-cron-poll-response.py` & `verify-deploy-gate.py` enforce `last_success_at`, partial error failure, and `inference_verified` evidence |
| Live Azure & Pages read-only probes | **PASS (pending rollout)** | SWA, Pages, CORS preflight, `/health*`, `/auth/capabilities` returned `200`; live ACA still runs `24ec1dc` (`mock`, SMTP unconfigured) until deployed |

---

## 2. Security, Dependency & Environment Disclosures

| Item | Status | Notes |
|---|---|---|
| `pip-audit --local` (backend `.venv`) | **PASS** | **0 vulnerabilities** (`finalsay 0.1.0` editable first-party package skipped). |
| `npm audit --omit=dev` (frontend production deps) | **PASS** | **0 vulnerabilities** (`npm audit` with dev tooling reports `10` dev-only advisories requiring breaking major `--force` jumps). |
| Positive live `SemanticComparisonModel` evaluation (`torch` + `sentence_transformers`) | **BLOCKED LOCALLY** | `requirements-ml.txt` weights not present in local Windows `.venv`; positive canary runs inside Azure Container image (`INSTALL_ML=true`) during `azure-deploy.yml`. |
| Docker container & PostgreSQL startup smoke (`check-production-image.sh` / `pg_smoke`) | **BLOCKED LOCALLY** | Docker Desktop Linux daemon not running on Windows host; `azure-deploy.yml` executes against PostgreSQL 16 in CI before deploying. |
| Solidity `forge test` | **NOT RUN LOCALLY** | Foundry `forge` CLI not installed locally; runs in `verify.yml` CI. |
| Production `min-replicas >= 1`, Semantic ML & SMTP env vars | **MANUAL CHECK** | Confirm Azure Container App (`finalsay-backend`) sets `FINALSAY_ENVIRONMENT=production`, `FINALSAY_COMPARISON_MODEL=semantic`, optional SMTP secrets, and `--min-replicas 1`. |

---

## 3. Release Promotion Steps (`fix/finalsay-continuous-verification` → `main`)

1. Review commits on `fix/finalsay-continuous-verification` and verify Azure Container App `finalsay-backend` (`finalsay-rg`) env vars/secrets (`FINALSAY_ENVIRONMENT=production`, `FINALSAY_COMPARISON_MODEL=semantic`, PostgreSQL, CORS origins, `FINALSAY_CRON_SECRET`).
2. Merge `fix/finalsay-continuous-verification` → `main` when approved to run `azure-deploy.yml` (which builds the `INSTALL_ML=true` image, validates `check-production-image.sh` against PostgreSQL 16, deploys, and runs `verify-deploy-gate.py --require-semantic`) and `deploy-pages.yml`.
3. Verify `python scripts/smoke-test-deployments.py` and `python scripts/verify-deploy-gate.py --api-url https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api --expected-sha <MAIN_SHA> --require-semantic`.
