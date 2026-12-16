# Final Test Report — FinalSay (`fix/finalsay-continuous-verification`)

## 1. Execution Summary
| Suite | Command | Result | Notes |
| :--- | :--- | :--- | :--- |
| Round Two Independent Checks | `pytest -v -o addopts= finalsay/tests/test_finalsay_recheck.py finalsay/tests/test_finalsay_followup.py` | **34 passed, 0 failed** | `14/14` recheck + `20/20` follow-up (improved from `20 passed, 14 failed` baseline). |
| Frontend Retry Deadline Check | `npm run test:unit -- src/api/retryDeadline.test.ts` | **1 passed, 0 failed** | `<= 25,000 ms` total GET retry budget enforced. |
| Backend Full Suite | `.\.venv\Scripts\python.exe -m pytest finalsay/tests -q -o addopts=` | **424 passed, 0 failed** | Runs against isolated SQLite + `MockComparisonModel` (`1` Starlette `httpx2` deprecation warning; `SemanticComparisonModel` tested via deterministic stubs). |
| Corpus Regression (`all`, `seed=42`) | `.\.venv\Scripts\python.exe -m finalsay.eval.corpus_regression --model mock --seed 42 --per-institution 50` | **PASS** (`200/200` top-1, `200/200` verbatim confirmed, `0` contradicted, `0/1600` altered confirmed, `0/40` unrelated confirmed) | 2,389 topic/source groups across all 4 institutions. |
| Corpus Regression (`holdout`, `seed=42`) | `.\.venv\Scripts\python.exe -m finalsay.eval.corpus_regression --model mock --seed 42 --split holdout --per-institution 25` | **PASS** (`100/100` top-1, `100/100` verbatim confirmed, `0` contradicted, `0/800` altered confirmed, `0/20` unrelated confirmed) | `group_overlap_count = 0` across `1,196` held-out topic/source groups. |
| Backend `compileall` & `pip check` | `python -m compileall -q finalsay && python -m pip check` | **PASS** (exit `0`) | Zero broken package requirements. |
| Frontend `vitest` | `npm run test:unit` | **21 passed, 0 failed** | `5` test files (`textDiff`, `resultCache`, `client`, `retryDeadline`, `ProtectedRoute`); zero console/act warnings. |
| TypeScript & Hosted Builds | `npx tsc -b && npm run build:hosted` (`/` and `/FinalSay-prototypes/`) | **PASS** (exit `0`) | Builds for both Azure Static Web Apps and GitHub Pages (`33` PWA precache entries). |
| Playwright E2E | `npm run test:e2e` (`npx playwright test`) | **6 passed, 0 failed** | Student, Admin, dedicated Reviewer (`/reviewer/case/:id`), dedicated Issuer publish -> student feed, Password Recovery UI, Altered Notice, `@media print`, keyboard focus, and 360px Mobile Accessibility. |
| Dependency Audits | `pip-audit --local` & `npm audit --omit=dev` | **0 production vulnerabilities** | `pip` upgraded to `26.3.1` (`0` Python findings). `npm audit` (with dev tooling) reports `10` dev-only advisories in `vite`/`esbuild`/`vitest`/`tinypool`/`workbox-build`/`glob`/`minimatch`. |
| Docker / Postgres Container Check | `docker info` | **BLOCKED / NOT EXECUTED** | Docker Desktop Linux daemon was not running on the local Windows host (`npipe:////./pipe/dockerDesktopLinuxEngine` unavailable). CI tests container startup in `azure-deploy.yml`. |

## 2. ML Evaluation Summary (`MockComparisonModel` + `compare_structured_facts`)
- **Full Corpus Regression (`eval/corpus_regression.py`, `mock`, `seed=42`, `split=all`)**: `verbatim_top1_rate = 1.0` (`200/200`), `verbatim_confirmed_rate = 1.0` (`200/200`), `verbatim_contradicted = 0`, `altered_confirmed = 0/1600`, `unrelated_confirmed = 0/40`.
- **Disjoint Holdout Split (`eval/corpus_regression.py`, `mock`, `seed=42`, `split=holdout`)**: `group_overlap_count = 0`, `verbatim_top1_rate = 1.0` (`100/100`), `verbatim_confirmed_rate = 1.0` (`100/100`), `verbatim_contradicted = 0`, `altered_confirmed = 0/800`, `unrelated_confirmed = 0/20`.
- **Note**: Live `SemanticComparisonModel` (`sentence-transformers/all-MiniLM-L6-v2` + `cross-encoder/nli-deberta-v3-small`) weights are verified via deterministic unit stubs in `test_semantic_model.py` and `test_phase1_verification_correctness.py`; live transformer inference requires the `requirements-ml.txt` Docker image (`INSTALL_ML=true`).
