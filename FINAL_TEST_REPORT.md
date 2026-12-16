# Final Test Report — FinalSay (`fix/audit-dec-2026`)

## 1. Execution Summary
| Suite | Command | Result | Notes |
| :--- | :--- | :--- | :--- |
| Backend `pytest` | `.\.venv\Scripts\python.exe -m pytest finalsay/tests -q -o addopts=''` | **381 passed, 0 failed** | Runs against isolated SQLite + `MockComparisonModel` (`torch`/`sentence_transformers` not installed in local `.venv`; `SemanticComparisonModel` tested with deterministic NLI/encoder stubs). |
| Corpus regression (`mock`) | `.\.venv\Scripts\python.exe -m finalsay.eval.corpus_regression --per-institution 50 --seed 42 --model mock` | **PASS** (`200/200` top-1, `200/200` verbatim confirmed, `0/1600` altered confirmed, `0/40` unrelated confirmed) | Seeded benchmark over `data/official_corpus.json.gz` across all 4 institutions. |
| Backend `compileall` | `.\.venv\Scripts\python.exe -m compileall -q finalsay` | **PASS** (exit 0) | All backend modules compile cleanly. |
| Frontend `vitest` | `npm run test:unit` | **17 passed, 0 failed** | `textDiff.test.ts`, `resultCache.test.ts`, `client.test.ts`, `ProtectedRoute.test.tsx`. |
| TypeScript check | `npx tsc -b` | **PASS** (exit 0) | Strict TS check across `apps/web`. |
| Production build | `npm run build` | **PASS** | PWA bundle (`33` precache entries). |
| Playwright E2E | `npm run test:e2e` | **5 passed, 0 failed** | Student, Admin, Reviewer queue, Issuer route protection, Password Recovery UI, Altered Notice, and 360px Mobile Accessibility. |
| Dependency audits | `pip-audit -r requirements.txt` & `npm audit --omit=dev` | **0 vulnerabilities** | Migrated to `PyJWT` + `bcrypt` and `react-router-dom` 7.x. |
| Docker build & Postgres container | `docker version` | **BLOCKED / NOT EXECUTED** | Docker Desktop daemon was not running on the local machine (`npipe:////./pipe/dockerDesktopLinuxEngine` unavailable). |

## 2. ML Evaluation Summary (`MockComparisonModel` + `compare_structured_facts`)
- Over the 8-case binary demonstration fixture in `test_mock_comparison_demonstration_benchmark_metrics` (`2` exact consistent, `6` factually altered): **Precision = 1.00**, **Recall = 1.00**, **FN = 0**, **FP = 0** (note: this is a small 8-case demonstration fixture, not a real-world held-out evaluation).
- Over the 200-notice / 1,600-variant `eval/corpus_regression.py` (`mock` mode): `verbatim_top1_rate = 1.00`, `verbatim_confirmed_rate = 1.00`, `verbatim_contradicted = 0`, `altered_confirmed = 0/1600`.
- Note: Live `SemanticComparisonModel` (`sentence-transformers/all-MiniLM-L6-v2` + `cross-encoder/nli-deberta-v3-small`) weights are verified via deterministic unit stubs in `test_semantic_model.py` and `test_phase1_verification_correctness.py`, while live transformer inference requires the `requirements-ml.txt` Docker environment (`INSTALL_ML=true`).
