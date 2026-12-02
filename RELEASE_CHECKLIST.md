# FinalSay Production Release Checklist (Microsoft Azure)

**Branch Reviewed:** `full-project-audit` (for promotion to `main`)  
**Production Host:** Microsoft Azure ONLY (Azure Static Web Apps + Azure Container Apps)  
**Zero Render Policy:** Verified (`git grep -i -E "onrender|render\.com|render\.yaml"` = 0 matches)

---

## 1. Automated Verification Gates

| Gate | Status | Evidence |
|---|---|---|
| Backend bytecode compilation (`compileall -q finalsay`) | **PASS** | Clean exit `0` |
| Backend full test suite (`pytest finalsay/tests`) | **PASS** | **342 / 342 passed** (`0` failed, `0` skipped) |
| Student Portal functional & E2E acceptance | **PASS** | `pytest` + Playwright E2E covering register, login, feed, search, submit, upload rejection, alerts, history, profile, password change, mobile `390x844`, logout |
| Admin Portal functional & E2E acceptance | **PASS** | `pytest` + Playwright E2E covering dashboard stats, user search/filter/toggle, notice CRUD, bulk review, CSV export, sources, integrity |
| Notice Verification Engine (4 tiers + guardrails) | **PASS** | Verified `"Verified against an authoritative source"`, `"Likely genuine but not independently confirmed"`, `"Suspicious"`, `"Unverified"`, reference-number mismatch, and non-proof seal/signature handling |
| Database consistency & migrations | **PASS** | Transaction rollback tests, unique constraints, cascade deletes, composite performance indexes |
| Authentication, RBAC & Upload security tests | **PASS** | Token revocation (`token_version`), rightmost-IP rate limiting, IDOR `404`, admin `403`, path traversal/executable/bomb rejection (`415`/`422`), CSP + `X-Frame-Options: DENY` |
| Performance & scalability checks | **PASS** | `admin/stats` (14→6 queries), `ingest/sources` $O(1)$ (5 queries for 25 institutions), GZip wire shrink (`-86%` to `-94%`), `index.js` split (`285.73 kB → 232.62 kB`), `SOURCE_MAP_COUNT=0` |
| Production Azure frontend build (`npm run build`) | **PASS** | Vite build (`VITE_BASE_URL="/"`) clean, Vitest **4 / 4**, Playwright Chromium **2 / 2** |
| Live Azure read-only health & readiness probes | **PASS** | SWA `https://lemon-grass-09a9c0e00.4.azurestaticapps.net/` -> `200`; ACA `/api/health` & `/api/health/ready` -> `200 {"status":"ok"}` |

---

## 2. Security, Dependency & Infrastructure Disclosures

| Item | Status | Notes |
|---|---|---|
| `npm audit fix` (non-breaking patches) | **PASS** | Resolved transitive `follow-redirects` high-severity advisories |
| `react-router` / `react-router-dom` v6.26.2 (`npm audit --omit=dev`) | **BLOCKED / DEFERRED** | Reports 1 moderate + 1 high advisory requiring breaking major upgrade (`react-router-dom@7.18.7`). Review and upgrade separately before treating dependency scan as zero-finding. |
| Static/DAST tools (`bandit`, `pip-audit`, `semgrep`, `OWASP ZAP`) | **NOT TESTED** | Not installed in local workspace environment |
| Azure CLI resource audit (`az` CLI backups, retention, Managed Identity, Log Analytics alerts) | **NOT TESTED** | `az` CLI is not installed in this local session; verify PostgreSQL PITR retention (`7–35d`), Blob soft-delete, and Azure Monitor alerts in Azure Portal |
| Production `min-replicas >= 1` & non-mock config | **MANUAL CHECK** | Confirm ACA revision sets `--min-replicas 1` (cold-start avoidance; observed initial cold-start timeout under 25s, succeeded on retry) and `FINALSAY_ENVIRONMENT=production` env vars |

---

## 3. Release Promotion Steps (`full-project-audit` → `main`)

1. Review the upstream `react-router-dom` v6 → v7 risk notice above and decide whether to schedule v7 migration prior to or immediately after rollout.
2. Confirm Azure Container Apps production secrets (`FINALSAY_JWT_SECRET`, `FINALSAY_DATABASE_URL`, `FINALSAY_CORS_ORIGINS`, `FINALSAY_COMPARISON_MODEL`, `FINALSAY_AZURE_BLOB_CONNECTION_STRING`) and Azure PostgreSQL automated backup retention in the Azure Portal.
3. Open and merge Pull Request **`full-project-audit` → `main`**.
4. Wait for GitHub Actions **Azure CI/CD (Test, Build & Deploy)** and **Azure Static Web Apps CI/CD** workflows on `main` to pass before verifying `/api/health/ready` on the updated revision.
