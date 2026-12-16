# Requirements Traceability Matrix — FinalSay

| Req ID | Requirement | Implementation Module(s) | Verification Test(s) |
| :--- | :--- | :--- | :--- |
| FR-1 | Auth, RBAC, rate limit, password reset | `backend/finalsay/auth.py`, `api/auth.py` | `test_security_audit.py`, `test_hardening_and_ml_eval.py` |
| FR-2 | Institutional scraping & advisory locks | `services/scrape_runtime.py`, `adapters/live.py` | `test_scrape_runtime.py`, `test_ingestion.py` |
| FR-3 | PDF/Image OCR & `extract-preview` | `services/extraction.py`, `api/ingestion.py` | `test_ingestion.py`, `test_verification_engine_and_db.py` |
| FR-4 | NLI + Structured factual diff | `models_iface/semantic_model.py`, `services/fact_diff.py`, `services/comparison.py` | `test_comparison.py`, `test_semantic_model.py`, `test_hardening_and_ml_eval.py` |
| FR-5 | Confidence gating & reviewer queue | `services/comparison.py`, `api/reviewer.py` | `test_reviewer.py`, `test_comparison.py` |
| FR-6 | SHA-256, PII redaction & Merkle proof | `services/extraction.py`, `services/provenance.py`, `models_iface/anchor.py` | `test_provenance.py`, `test_polygon_anchor.py`, `test_extraction.py` |
| FR-7 | Student & Admin React portals | `apps/web/src/pages/*`, `apps/web/src/styles.css` | `vitest`, `tsc -b`, `e2e/app.spec.ts`, `e2e/hardening.spec.ts` |
| NFR-1 | Production security & Azure config | `config.py`, `main.py`, `staticwebapp.config.json` | `test_production_config.py`, `test_security_and_azure.py` |
| NFR-2 | Health probes & DB pooling/indexes | `db.py`, `migrations.py`, `main.py` | `test_migrations.py`, `test_performance_scalability.py` |
