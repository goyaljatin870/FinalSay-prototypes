# System Architecture — FinalSay

## 1. High-Level System Architecture

```mermaid
flowchart TB
    User[Browser / PWA Client] -->|HTTPS + JWT| SWA[Azure Static Web Apps\nReact 18 + Vite + Workbox]
    SWA -->|REST JSON / Multipart| ACA[Azure Container Apps\nFastAPI + Uvicorn]
    ACA -->|SQLAlchemy Pool + SSL| PG[(Azure Database for PostgreSQL\nFlexible Server)]
    ACA -->|Redacted UTF-8 .txt| BLOB[(Azure Blob Storage)]
    ACA -->|Local CPU Inference| ML[SentenceTransformer + DeBERTa NLI\n+ Structured Fact Diff]
    ACA -->|PDF / Image OCR| OCR[pypdf + PyMuPDF + Tesseract]
    ACA -->|Optional Tx| POLY[Polygon Amoy Contract]
    GHA[GitHub Actions\nscheduled-poll.yml] -->|POST /api/ingest/cron?wait=false| ACA
```

## 2. Azure Deployment Architecture

```mermaid
flowchart LR
    Repo[GitHub main branch] --> CI[verify.yml\npytest + vitest + tsc + vite build]
    CI --> DeployBE[azure-deploy.yml\nDocker Build -> GHCR -> Azure Container Apps]
    CI --> DeployFE[Azure Static Web Apps Deploy / GitHub Pages]
    DeployBE --> Health[GET /api/health/ready & /api/health/ml]
```

## 3. Core Domain Class Diagram

```mermaid
classDiagram
    class User {
        +int id
        +string email
        +string role
        +int institution_id
        +bool active
    }
    class Institution {
        +int id
        +string name
        +string slug
        +string scrape_type
        +string source_url
        +bool poll_enabled
    }
    class Notice {
        +int id
        +string kind
        +int institution_id
        +string redacted_text
        +string sha256
        +string admin_status
        +int version_no
        +bool is_current
    }
    class RelationEdge {
        +int id
        +int src_notice_id
        +int dst_notice_id
        +string label
        +float confidence
        +string student_verdict
        +string status
    }
    class ReviewCase {
        +int id
        +int edge_id
        +string status
        +string resolution_label
    }
    class MerkleRoot {
        +int id
        +string day
        +string root_hash
        +string anchor_kind
        +string anchor_status
    }
    Institution "1" --> "*" Notice
    User "1" --> "*" Notice : submits
    Notice "1" --> "*" RelationEdge : src/dst
    RelationEdge "1" --> "0..1" ReviewCase
    Notice "*" --> "*" MerkleRoot : via MerkleProof
```

## 4. Data Flow & Notice Verification Sequence

```mermaid
sequenceDiagram
    actor Student
    participant UI as React SubmitPage / ResultPage
    participant API as FastAPI /api/ingest
    participant OCR as extraction.py + redact.py
    participant ML as semantic_model.py + fact_diff.py
    participant DB as PostgreSQL

    Student->>UI: Upload PDF/Image or paste text
    opt Preview & Edit OCR
        UI->>API: POST /api/ingest/extract-preview
        API->>OCR: pypdf / PyMuPDF + Tesseract
        OCR-->>UI: Extracted text (editable)
    end
    UI->>API: POST /api/ingest/submit
    API->>OCR: Extract, validate magic bytes & redact PII
    API->>ML: Rank candidates -> NLI -> compare_structured_facts()
    ML-->>API: label, confidence, detected_differences, student_verdict
    API->>DB: Persist Notice + RelationEdge + optional ReviewCase
    API-->>UI: ComparisonResponse
    UI-->>Student: Verdict, Factual Diff Table, Side-by-Side Highlight & Print PDF
```

## 5. Authentication & Activity Flows

```mermaid
sequenceDiagram
    actor User
    participant UI as LoginPage
    participant Auth as /api/auth/login
    participant DB as PostgreSQL
    User->>UI: Submit email + password
    UI->>Auth: POST /api/auth/login (OAuth2 form)
    Auth->>DB: Check AuthRateLimitEvent & verify Argon2/bcrypt hash
    alt Valid active user
        Auth-->>UI: JWT Bearer token (sub, role, exp)
    else Invalid / rate-limited
        Auth-->>UI: HTTP 401 or 429
    end
```

```mermaid
flowchart TD
    Start([Notice Submitted]) --> Extract[Extract & Validate Document]
    Extract --> Redact[Mask PII & Compute SHA-256]
    Redact --> Match{Official Match Found?}
    Match -- No --> NotFound[NOT_FOUND + Open ReviewCase]
    Match -- Yes --> Listing{Listing-Only Source?}
    Listing -- Yes --> Manual[NEEDS_MANUAL_VERIFICATION]
    Listing -- No --> FactCheck[Run NLI + Structured Fact Diff]
    FactCheck --> Diff{Factual Diff or Conflict?}
    Diff -- Yes --> Contradicted[CONTRADICTED / Suspicious]
    Diff -- No --> Gate{Confidence >= Threshold?}
    Gate -- Yes --> Confirmed[CONFIRMED]
    Gate -- No --> Manual
```
