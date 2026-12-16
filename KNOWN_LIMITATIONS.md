# Known Limitations — FinalSay

1. **Semantic Model Weights in Minimal Local Environments**: When `torch` and `sentence-transformers` are not installed (or `FINALSAY_COMPARISON_MODEL=mock`), local testing uses the deterministic `MockComparisonModel`. Production Docker images bake `INSTALL_ML=true` with CPU PyTorch and Hugging Face model artifacts.
2. **Listing-Only Official Portals**: Some university portals publish scanned or externally hosted PDFs that fail automated download/OCR; FinalSay marks these as `listing_only` and routes matching submissions to `NEEDS_MANUAL_VERIFICATION` instead of guessing.
3. **Unauthenticated/Blocked External Scrapes**: Institutional portals protected by anti-bot/WAF rules or temporary downtime cannot be synced until accessible.
4. **Optional External Services**: Password reset emails require configured SMTP credentials (`FINALSAY_SMTP_HOST`, etc.); Polygon Amoy public anchoring requires `FINALSAY_ANCHOR=polygon` and funded RPC credentials (defaults to `local` hash-chain anchoring).
5. **Local Docker Verification**: Docker Desktop daemon was stopped during the final local validation session, so `Dockerfile` and PostgreSQL container runtime tests require running `docker compose up --build` in an active Docker environment.
