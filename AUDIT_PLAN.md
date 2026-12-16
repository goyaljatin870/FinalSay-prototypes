# FinalSay Audit & Fix Plan (`fix/audit-dec-2026`)

## Role and Goal
Senior full-stack engineer, QA lead and security reviewer working on FinalSay, a university software engineering project that verifies forwarded campus notices against official notices.
Stack: FastAPI, SQLAlchemy and PostgreSQL/SQLite (`backend/`), React 18, TypeScript and Vite (`apps/web/`), Azure Container Apps and Static Web Apps, a GitHub Pages mirror, and GitHub Actions.
Repository: `https://github.com/goyaljatin870/FinalSay-prototypes` (`main` @ `6cf0901`). Local root: `C:\Users\goyal\Downloads\FinalSay-prototype-main 3\FinalSay-prototype-main 3\FinalSay-prototype-main`.

Most important property: **FinalSay must never tell a student that an altered notice is verified.**

## Working Rules
- Work on `fix/audit-dec-2026`. Never push or merge to `main` without explicit approval.
- Never print, commit, or change secrets. Do not run commands against production DB or change Azure resources.
- For each bug: write a failing test first, fix it, then run the whole suite. One focused commit per task.
- Do not weaken or delete a test to make it pass. Do not tune rules to specific test fixtures.
- Do not invent results, accuracy numbers or human annotations.
- Stop after each phase, summarise, and wait for user go-ahead.

## Phases
- **Phase 1 (P0): Verification correctness**: 1.1 Forged header lines reported as verified; 1.2 Genuine notices matched to wrong notice (exact match + TF-IDF/BM25 + cached per-institution index); 1.3 Altered copies confirmed & 4 verbatim contradicted cases diagnosed; 1.4 Permanent 200+ notice regression benchmark (`eval/corpus_regression.py`); 1.5 Wording of uncertain results ("conflict" only when specific conflicting fact from matched official notice exists).
- **Phase 2 (P1): Deployment and reliability**: 2.1 Bicep storage env var names; 2.2 Password reset SMTP & `/api/health/details` state; 2.3 Cold start & persisted embeddings; 2.4 Hourly polling / ACA Job + per-institution last successful sync; 2.5 CI gating (`deploy-pages.yml` + reusable workflow); 2.6 CORS + smoke test script.
- **Phase 3 (P1): Security and dependencies**: 3.1 `npm audit` (`react-router-dom` 7.x, `vitest`, `vite`); 3.2 `pip-audit` (`PyJWT`, `bcrypt`, lockfile); 3.3 Auth timing, lockout, self-reg, `/api/health/details`, `localStorage`.
- **Phase 4 (P2): Code defects and maintainability**: 4.1 `_validate_upload_filename` `.sh` substring bug; 4.2 `alerts.py` dead ternary; 4.3 `pytest` modifying `seed/fixtures/` + `.gitattributes`; 4.4 Split `adapters/live.py` & `services/comparison.py`, Alembic assessment.
- **Phase 5 (P2): Tests**: Frontend component tests, E2E reviewer/issuer/reset/tampered-notice tests, 360px mobile + axe a11y, Foundry contract tests + Docker/Postgres smoke test.
- **Phase 6 (P1): Documentation**: Reconcile mismatches (6.1), honest evaluation reporting (6.2), expand SRS & traceability (6.3), consolidate `docs/final-report/` (6.4).
