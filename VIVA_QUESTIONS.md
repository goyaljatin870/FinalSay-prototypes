# Viva Questions and Answers — FinalSay

1. **What problem does FinalSay solve?**
   It verifies forwarded campus notices (WhatsApp text, PDFs, screenshots) against official institutional portal records, detecting subtle factual tampering (altered dates, fees, times, rooms, reference numbers, or status flips) that students could otherwise miss.
2. **Why combine NLI with `fact_diff.py` instead of relying purely on cosine similarity or NLI?**
   A forged notice that changes one date or fee (`15 March` -> `18 March`, `Rs. 500` -> `Rs. 5000`) still has very high cosine similarity and often high NLI entailment on surrounding boilerplate. `compare_structured_facts()` explicitly extracts and compares dates, monetary amounts, times, venues, course codes, semesters, reference numbers, and negations so a factual conflict overrides `consistent`.
3. **Are model confidence scores calibrated probabilities?**
   No. FinalSay explicitly labels NLI/similarity scores as comparative model ranking evidence and applies a separate gating threshold (`confidence_threshold = 0.20`) rather than presenting raw softmax outputs as probabilities of authenticity.
4. **How is PII handled?**
   `services/extraction.py` masks phone numbers, emails, Aadhaar/PAN patterns, and personal names before persistence. Azure Blob Storage stores only the redacted UTF-8 `.txt` artifact, never raw uploaded files.
5. **How does FinalSay ensure production safety on Microsoft Azure?**
   Production mode (`FINALSAY_ENVIRONMENT=production`) forbids `mock` models, SQLite fallback, wildcard CORS, and localhost `FINALSAY_PUBLIC_APP_URL`. PostgreSQL advisory locks (`88421001`, `88421002`) coordinate migrations and scraping across Container Apps replicas, and `auth_rate_limit_event` shares rate-limit windows across replicas.
6. **How does integrity verification work?**
   Notice hashes (`sha256`) are grouped into daily UTC `MerkleRoot`s with per-notice `MerkleProof`s, anchored either via a local tamper-evident `AnchorBlock` hash chain or optionally on Polygon Amoy.
