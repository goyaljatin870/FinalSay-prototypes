# API Documentation — FinalSay

All endpoints are served under `/api` (with `/health` and `/api/health*` for liveness/readiness). Authentication uses `Authorization: Bearer <jwt>`.

## Health & Readiness
- `GET /health`, `GET /api/health` (Public): Liveness probe (`{"status": "ok"}`).
- `GET /api/health/ready` (Public): Database readiness check (`SELECT 1`).
- `GET /api/health/ml` (Public): Configured comparison model (`mock` / `semantic` / `hf`) and local cache status.
- `GET /api/health/details` (Public): Combined DB + ML readiness summary.

## Authentication (`/api/auth`)
- `POST /api/auth/register` (Public, rate-limited): Register student account (min 8 chars + letter + digit). Returns `201 UserOut`.
- `POST /api/auth/login` (Public, IP + per-account rate-limited): OAuth2 form (`username`, `password`) -> `200 Token`.
- `GET /api/auth/me` (Authenticated): Current user profile.
- `PATCH /api/auth/me` (Authenticated): Update `display_name` and/or student `institution_id`.
- `PATCH /api/auth/me/institution` (Student): Switch selected college (clears follows from previous college).
- `POST /api/auth/change-password` (Authenticated, rate-limited): Verify `current_password` and set new password.
- `POST /api/auth/forgot-password` (Public, rate-limited): Generate single-use expiring reset token; emails via SMTP when configured.
- `POST /api/auth/reset-password` (Public, rate-limited): Atomically consume single-use token and update password hash.
- `POST /api/auth/logout` (Authenticated): Client-session termination acknowledgement.

## Ingestion & Verification (`/api/ingest`, `/api/compare`)
- `POST /api/ingest/extract-preview` (Authenticated): Extract and return OCR/PDF text (`ExtractPreviewResponse`) before submission.
- `POST /api/ingest/submit` (Student/Admin): Submit multipart `text` OR `file` (PDF/PNG/JPEG/GIF/WEBP <= 20 MB), redact PII, match official corpus, run NLI + `compare_structured_facts`, and return `ComparisonResponse`.
- `GET /api/ingest/submissions/{id}/result` (Owner/Admin): Retrieve persisted `ComparisonResponse` including `detected_differences`, `model_version`, `submitted_at`, `verified_at`, and `limitations`.
- `POST /api/compare/{submission_id}` (Owner/Admin): Re-run comparison against latest official notices.
- `POST /api/ingest/fetch` (Admin): Run live institution adapters synchronously.
- `POST /api/ingest/cron` (`X-Cron-Secret` or Admin): Scheduled poll endpoint (`wait=true` synchronous or `wait=false` background execution).
- `GET /api/ingest/sources` (Admin), `POST /api/ingest/sources` (Admin), `PATCH /api/ingest/sources/{id}` (Admin): Manage institutions.
- `GET /api/ingest/runs` (Admin), `GET /api/ingest/schedule` (Admin), `PATCH /api/ingest/schedule` (Admin): Sync logs and polling interval.

## Notices & Alerts (`/api/notices`, `/api/alerts`)
- `GET /api/institutions` (Public): Active institutions with current notice counts.
- `GET /api/notices/student/feed` (Student): Paginated, searchable, month-filterable feed for student's college.
- `GET /api/notices/student/history` (Student): Paginated verification history.
- `GET /api/notices/{id}` (Authenticated, role/owner-scoped): Notice detail and extracted fields.
- `GET /api/alerts`, `POST /api/alerts/follows/{notice_id}`, `DELETE /api/alerts/follows/{notice_id}`, `POST /api/alerts/categories` (Student): Notice and topic follow notifications.

## Reviewer, Issuer, Admin & Provenance
- `GET /api/review/queue`, `POST /api/review/{case_id}/resolve`, `GET/POST /api/review/benchmark/*` (Reviewer/Admin).
- `GET /api/issuer/institutions`, `GET /api/issuer/published`, `POST /api/issuer/publish` (Issuer).
- `GET /api/admin/stats`, `GET /api/admin/activity`, `GET/PATCH /api/admin/users*`, `GET/POST/PATCH/DELETE /api/admin/notices*`, `POST /api/admin/notices/bulk-review`, `GET /api/admin/notices/export` (Admin).
- `POST /api/provenance/build`, `POST /api/provenance/retry/{root_id}`, `GET /api/provenance/verify/{notice_id}` (Admin/Authenticated).
