# Software Requirements Specification (SRS) — FinalSay

## 1. Purpose and Scope
FinalSay is a university notice verification portal that enables students, reviewers, institutional issuers, and administrators to verify forwarded academic notices (text, PDF, or image) against official institutional notice records, detect factual tampering, and audit provenance using SHA-256 hashing and Merkle proofs.

## 2. User Roles and Use Cases

```mermaid
flowchart LR
    Student([Student]) --> UC1[Register & Select Institution]
    Student --> UC2[Browse & Search Official Notices]
    Student --> UC3[Submit Notice Text / PDF / Image]
    Student --> UC4[Preview & Edit Extracted OCR Text]
    Student --> UC5[View Verdict, Factual Diff & PDF Report]
    Student --> UC6[Follow Notices & Topic Alerts]

    Reviewer([Reviewer]) --> UC7[Inspect Gated / Unresolved Cases]
    Reviewer --> UC8[Resolve Relationship Label & Rationale]
    Reviewer --> UC9[Annotate Benchmark & Compute Kappa]

    Issuer([Issuer]) --> UC10[Publish Official Notice for Granted Institution]

    Admin([Administrator]) --> UC11[Manage Institutions & Trigger Sync]
    Admin --> UC12[Manage Users, Roles & Active Status]
    Admin --> UC13[Review, Flag, Archive & Export Notices]
    Admin --> UC14[Build Daily Merkle Roots & Verify Anchors]
```

## 3. Functional Requirements
- **FR-1 Authentication & RBAC**: JWT Bearer authentication (`HS256` via `PyJWT`), `bcrypt` password hashing, role-based dependencies (`student`, `reviewer`, `issuer`, `admin`), single-use expiring password reset tokens, and PostgreSQL-backed sliding-window rate limiting.
- **FR-2 Official Source Synchronization**: Automated and manual scraping across configured institutional portals (`thapar_html`, `nitj_api`, `iitb_html`, `vtu_examination`, `du_examination`, `mumbai_circulars`, plus the generic HTML adapter) with `source_url` normalization, retry/backoff, PDF extraction, `last_successful_sync_at` tracking, and advisory-lock concurrency protection.
- **FR-3 Document Extraction & OCR**: Embedded PDF text extraction via `pypdf` with automatic `PyMuPDF` + `Tesseract OCR` fallback for scanned/hybrid PDFs and image uploads (`PNG`, `JPEG`, `GIF`, `WEBP`), plus `/api/ingest/extract-preview` for pre-submission review.
- **FR-4 Notice Verification & Factual Diff Engine**: Candidate retrieval (`SentenceTransformer` embeddings + lexical fallback), three-way NLI classification (`DeBERTa-v3-small` or deterministic `MockComparisonModel`), and structured factual difference checks (`fact_diff.py`) across dates, fee amounts, times, venues, course codes, academic years/semesters, reference numbers, departments, negations, and status flips.
- **FR-5 Confidence Gating & Reviewer Queue**: Submissions below `confidence_threshold` or labeled `unresolved` create `ReviewCase` entries for human adjudication.
- **FR-6 Provenance & Integrity**: SHA-256 content hashing (`services/extraction.py` PII masking before storage/Blob archiving), daily `MerkleRoot` + `MerkleProof` generation, and local hash-chain or Polygon Amoy anchoring.
- **FR-7 Student & Admin Portals**: React 18 + Vite PWA hosted on Azure Static Web Apps with accessible forms, side-by-side highlighted comparison, printable PDF report, and admin telemetry.

## 4. Non-Functional Requirements
- **NFR-1 Security**: Strict CORS allowlist, security headers (`CSP`, `X-Frame-Options: DENY`, `nosniff`), magic-byte upload validation (`20 MB` cap), no raw PII in Azure Blob Storage, and no production fallback to SQLite or `mock` comparison model.
- **NFR-2 Reliability & Scalability**: PostgreSQL connection pooling (`pool_size=10`, `max_overflow=20`), advisory lock (`88421001` migrations, `88421002` scraping), separate `/api/health`, `/api/health/ready`, `/api/health/ml`, and `/api/health/details` probes.
- **NFR-3 Hosting**: Microsoft Azure only (`Azure Static Web Apps`, `Azure Container Apps`, `Azure Database for PostgreSQL`, `Azure Blob Storage`).
