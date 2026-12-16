# Security and Privacy Architecture — FinalSay

## 1. Authentication & Session Controls
- Passwords hashed with `bcrypt` directly (72-byte safe) and enforced at >= 8 characters with letters and numbers on registration, password change, and password reset; JWT Bearer (`HS256`) issued and verified via `PyJWT`.
- JWT (`HS256`) tokens carry `sub`, `role`, `iat`, `exp`, and are verified against active database users and matching roles on every protected request.
- Login, registration, password change, and password reset are protected by IP + per-account sliding-window rate limiting (`auth_rate_limit_event` in PostgreSQL for multi-replica enforcement).
- Password reset tokens are stored only as SHA-256 hashes, expire after 30 minutes, invalidate prior unused tokens, and are consumed atomically via conditional `UPDATE`.

## 2. Authorization & Data Isolation
- Every privileged endpoint enforces backend role checks via `require_role(...)`.
- Students can only access their own submissions, history, follows, and alerts (`ensure_notice_access`), and only browse active notices from their selected institution.

## 3. PII Redaction & File Upload Safety
- Before database persistence or Azure Blob Storage archival, `services/extraction.py` masks phone numbers, email addresses, Aadhaar/PAN patterns, and personal names while preserving reference numbers and fee figures.
- Only redacted UTF-8 `.txt` artifacts are uploaded to Azure Blob Storage (`azure_storage.py`) — raw uploaded files are never stored in Blob Storage.
- Uploads enforce a 20 MB cap, magic-byte PDF verification (`%PDF`), Pillow image verification (`PNG`, `JPEG`, `GIF`, `WEBP`), and sanitized filenames.

## 4. Production Hardening
- `FINALSAY_ENVIRONMENT=production` requires a non-default >= 32-char `FINALSAY_JWT_SECRET`, PostgreSQL (`postgresql+psycopg2://...`), explicit HTTPS `FINALSAY_CORS_ORIGINS` (no `*`), HTTPS `FINALSAY_PUBLIC_APP_URL` (no `localhost`), and forbids `mock` comparison model.
- Security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Strict-Transport-Security`, and `Content-Security-Policy`) are applied on both FastAPI responses and Azure Static Web Apps (`staticwebapp.config.json`).
