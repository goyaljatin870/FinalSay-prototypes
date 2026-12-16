# Final Test Report — FinalSay (`final-hardening`)

## 1. Execution Summary
| Suite | Command | Result | Notes |
| :--- | :--- | :--- | :--- |
| Backend `pytest` | `.\.venv\Scripts\python.exe -m pytest finalsay/tests -q -o addopts=''` | **357 passed, 0 failed** (355.74s) | Includes 6 new hardening/ML eval tests in `test_hardening_and_ml_eval.py`. Runs against isolated SQLite + `MockComparisonModel` (`torch`/`sentence_transformers` not installed in local `.venv`). |
| Backend `compileall` | `.\.venv\Scripts\python.exe -m compileall -q finalsay` | **PASS** (exit 0) | All backend modules compile cleanly. |
| Frontend `vitest` | `npm run test:unit` | **5 passed, 0 failed** (4.75s) | `src/api/client.test.ts` |
| TypeScript check | `npx tsc -b` | **PASS** (exit 0) | Strict TS check across `apps/web`. |
| Production build | `npm run build` | **PASS** (2.72s) | PWA bundle (`33` precache entries, `373.76 KiB`). |
| Playwright E2E | `npm run test:e2e` | **3 passed, 0 failed** (22.4s) | Covers Student journey, Admin journey, and Landing/404/Forgot+Reset Password hardening routes. |
| Docker build & Postgres container | `docker version` | **BLOCKED / NOT EXECUTED** | Docker Desktop daemon was not running on the local machine (`npipe:////./pipe/dockerDesktopLinuxEngine` unavailable). |

## 2. ML Evaluation Summary (`MockComparisonModel` + `compare_structured_facts`)
- Over the 8-case binary demonstration benchmark in `test_mock_comparison_demonstration_benchmark_metrics` (`2` exact consistent, `6` factually altered: date, fee, exam time, registration open/closed, mandatory/optional, auditorium venue): **Precision = 1.00**, **Recall = 1.00**, **FN = 0**, **FP = 0**.
- Note: Live `SemanticComparisonModel` (`BAAI/bge-small-en-v1.5` + `cross-encoder/nli-deberta-v3-small`) weights are verified via unit mocks in `test_semantic_model.py`, while live transformer inference requires the `requirements-ml.txt` Docker environment (`INSTALL_ML=true`).
