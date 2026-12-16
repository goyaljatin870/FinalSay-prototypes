# Test Plan — FinalSay

## 1. Objectives
Verify correctness, role-based access control, factual tamper detection, OCR extraction resilience, database integrity, and end-to-end browser workflows before any Azure deployment.

## 2. Test Layers
1. **Backend Unit & API Integration (`pytest`)**:
   - Auth, RBAC, rate limiting, password reset atomicity (`test_auth.py`, `test_security_audit.py`, `test_security_and_azure.py`)
   - Comparison engine, semantic NLI, structured factual diff (`test_comparison.py`, `test_semantic_model.py`, `test_hardening_and_ml_eval.py`)
   - Ingestion, OCR error handling, Blob PII safety (`test_ingestion.py`, `test_verification_engine_and_db.py`)
   - Scraping runtime, advisory locks, migrations, provenance, Polygon Amoy (`test_scrape_runtime.py`, `test_migrations.py`, `test_provenance.py`, `test_polygon_anchor.py`)
   - Performance & SQL query-count bounds (`test_performance_scalability.py`)
2. **Frontend Unit & Build (`vitest`, `tsc -b`, `vite build`)**:
   - Client URL/error handling (`src/api/client.test.ts`), strict TypeScript compilation, production PWA bundle.
3. **End-to-End Browser (`Playwright`)**:
   - Student journey (`e2e/app.spec.ts`): register -> feed -> search -> submit conflicting notice -> spoofed upload 422 -> topic alert -> history -> profile -> admin route blocked (403).
   - Admin journey (`e2e/app.spec.ts`): login -> dashboard stats -> user search -> notice create/bulk-review/export -> sources -> logout.
   - Hardening routes (`e2e/hardening.spec.ts`): landing page `/`, `/forgot-password` -> `/reset-password`, `404` fallback.
4. **Smart Contract (`forge test`)**: Solidity anchor contract tests in `contracts/`.

## 3. Isolated Test Environment
- Tests use temporary per-run SQLite databases (`tmp_path`), `MockComparisonModel`, and synthetic test accounts (`e2e-student-*@example.com`). Production databases are never touched.
