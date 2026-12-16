# FinalSay Production Release Checklist (Microsoft Azure)

**Branch Reviewed:** `fix/finalsay-continuous-verification` (for promotion to `main`)
**Production Host:** Microsoft Azure ONLY (Azure Static Web Apps + Azure Container Apps)
**Zero Render Policy:** Verified (`git grep -i -E "onrender|render\.com|render\.yaml"` = 0 matches)

---

## 1. Automated Verification Gates

| Gate | Status | Evidence |
|---|---|---|
| Backend bytecode compilation (`compileall -q finalsay`) & `pip check` | **PASS** | Clean exit `0` |
| Backend full test suite (`pytest finalsay/tests -q -o addopts=`) | **PASS** | **424 / 424 passed** (`0` failed, `0` skipped, including `34/34` independent recheck + follow-up cases) |
| Corpus regression benchmarks (`mock` full + disjoint holdout) | **PASS** | Full (`200/200` top-1, `0/1600` altered); Holdout (`100/100` top-1, `0/800` altered, `group_overlap_count=0`) |
| Student Portal functional & E2E acceptance | **PASS** | `pytest` + Playwright E2E covering register, login, feed, search, submit, upload rejection, alerts, history, reload + `@media print`, 360px mobile, logout |
| Admin, Reviewer & Issuer workflows + RBAC | **PASS** | Playwright E2E verified dedicated reviewer resolution at `/reviewer/case/:id`, persisted queue removal, dedicated issuer publish -> student feed, and role isolation |
| Database consistency & migrations | **PASS** | Transaction rollback tests, unique constraints, immutable `RelationEdge` evidence columns (`candidate_sha256`, `extraction_sha256`, `detected_differences_json`), composite performance indexes |
| Authentication, RBAC & Upload security tests | **PASS** | `PyJWT` + `bcrypt`, `token_version` invalidation on password change, rightmost-IP rate limiting, IDOR `404`, admin `403`, path traversal/executable/bomb rejection (`415`/`422`), CSP + `X-Frame-Options: DENY` |
| Frontend Vitest & Hosted Builds (`/` and `/FinalSay-prototypes/`) | **PASS** | `tsc -b` clean, Vitest **21 / 21**, Playwright Chromium **6 / 6**, both hosted builds clean (`33` precache entries) |
| GitHub Actions workflow syntax & poll validator | **PASS** | All 4 `.github/workflows/*.yml` files parse cleanly via PyYAML (`scheduled-poll.yml` YAML indentation defect fixed via `scripts/check-cron-poll-response.py`) |
| Live Azure & Pages read-only probes | **PASS (with cold-start caveat)** | SWA, GitHub Pages, CORS preflight, `/api/health*`, and `/auth/capabilities` returned `200` on retry after initial 30s ACA cold-start timeout; live ACA revision currently runs `24ec1dc` (`mock` mode) pending deploy |

---

## 2. Security, Dependency & Infrastructure Disclosures

| Item | Status | Notes |
|---|---|---|
| `pip-audit --local` (backend `.venv`) | **PASS** | **0 vulnerabilities** after upgrading `pip` to `26.3.1` (also updated in `Dockerfile` and `verify.yml`). |
| `npm audit --omit=dev` (frontend production deps) | **PASS** | **0 vulnerabilities** (`react-router-dom` 7.x). Full `npm audit` reports `10` dev/build-only advisories in `vite`/`esbuild`/`vitest`/`tinypool`/`workbox-build`/`glob`/`minimatch` requiring major `--force` upgrades. |
| Docker container & PostgreSQL startup smoke | **BLOCKED LOCALLY** | Docker Desktop Linux daemon not running on Windows host; `azure-deploy.yml` executes `scripts/check-production-image.sh` against PostgreSQL 16 in CI before deploying. |
| Solidity `forge test` | **NOT RUN LOCALLY** | Foundry `forge` is not installed locally; `verify.yml` runs Foundry contract tests in CI. |
| Production `min-replicas >= 1`, Semantic ML & SMTP env vars | **MANUAL CHECK** | Confirm Azure Container App (`finalsay-backend`) sets `FINALSAY_ENVIRONMENT=production`, `FINALSAY_COMPARISON_MODEL=semantic`, `FINALSAY_REQUIRE_SEMANTIC=true` var, optional SMTP secrets, and `--min-replicas 1` to avoid cold-start timeouts. |

---

## 3. Release Promotion Steps (`fix/finalsay-continuous-verification` → `main`)

1. Review the branch diff on `fix/finalsay-continuous-verification` and confirm `FINALSAY_*` secrets/env vars on Azure Container App `finalsay-backend` (`finalsay-rg`).
2. Merge `fix/finalsay-continuous-verification` into `main` and push when approved.
3. Wait for **Azure CI/CD (Test, Build & Deploy)** and **Deploy Frontend to GitHub Pages** to complete on `main`, then verify `python scripts/verify-deploy-gate.py --api-url <API_URL> --expected-sha <MAIN_SHA>` and `python scripts/smoke-test-deployments.py`.
