# Database Design — FinalSay

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
    INSTITUTION ||--o{ USER : "enrolled_in"
    INSTITUTION ||--o{ NOTICE : "publishes"
    INSTITUTION ||--o{ ISSUER_INSTITUTION : "grants"
    INSTITUTION ||--o{ SCRAPE_RUN : "logs"
    USER ||--o{ NOTICE : "submits"
    USER ||--o{ PASSWORD_RESET_TOKEN : "owns"
    USER ||--o{ NOTICE_FOLLOW : "follows"
    USER ||--o{ CATEGORY_FOLLOW : "subscribes"
    USER ||--o{ STUDENT_NOTIFICATION : "receives"
    NOTICE ||--o{ NOTICE_FIELD : "extracts"
    NOTICE ||--o{ NOTICE_DOCUMENT_EXTRACTION : "supplements"
    NOTICE ||--o{ RELATION_EDGE : "compares"
    RELATION_EDGE ||--o| REVIEW_CASE : "escalates"
    MERKLE_ROOT ||--o{ MERKLE_PROOF : "proves"
    MERKLE_ROOT ||--o| ANCHOR_BLOCK : "chains"
```

## 2. Core Tables & Indexes
- `user`: `id`, `email` (unique + functional lower index `ix_user_email_lower`), `password_hash` (Argon2/bcrypt), `role`, `institution_id` (FK `institution.id`), `active`, `created_at`.
- `institution`: `id`, `name`, `slug` (unique), `source_url`, `scrape_type`, `active`, `poll_enabled`, `last_polled_at`, `last_error`.
- `notice`: `id`, `kind` (`official`/`submission`), `institution_id`, `submitted_by`, `title`, `redacted_text`, `supplemental_extracted_text`, `sha256` (indexed), `source_url`, `source_key`, `source_state`, `admin_status`, `version_no`, `is_current`, `previous_version_id` (indexed).
- `notice_field`, `notice_document_extraction`: structured extracted fields and linked official PDF page extractions.
- `relation_edge` & `review_case`: comparison labels, `confidence`, `evidence_json`, `student_verdict`, `student_summary`, `candidate_score`, and human review status.
- `auth_rate_limit_event`: PostgreSQL-shared sliding-window buckets (`bucket_key`, `created_at`) for multi-replica login/auth throttling.
- `merkle_root`, `merkle_proof`, `anchor_block`: daily Merkle roots and tamper-evident local hash-chain or Polygon Amoy anchor metadata.

## 3. Initialization, Migrations, Concurrency, Backup & Rollback
- **Migrations**: `backend/finalsay/migrations.py` (`initialize_database(engine)` + `migration_lock(engine)` using PostgreSQL advisory lock `88421001`) creates tables idempotently and adds missing columns/indexes (`ADD COLUMN IF NOT EXISTS`). `scripts/docker-entrypoint.sh` runs initialization once before starting `uvicorn` with `FINALSAY_SKIP_STARTUP_MIGRATIONS=1`.
- **PostgreSQL Connection**: Production requires `postgresql+psycopg2://...` with `sslmode=require` and SQLAlchemy pooling (`pool_size=10`, `max_overflow=20`, `pool_recycle=1800`, `pool_pre_ping=True`). SQLite is preserved only for local development and automated testing.
- **Backup & Restore**: Azure Database for PostgreSQL Flexible Server retains automated daily backups (7-day retention in `infra/azure/main.bicep`). Manual logical backup/restore uses `pg_dump --format=custom` and `pg_restore --clean --if-exists`.
- **Rollback**: Never drop tables in production; roll back by redeploying the previous container image tag from GHCR (`az containerapp update --image ghcr.io/<owner>/finalsay-backend:<sha>`), as additive schema migrations remain backward-compatible.
