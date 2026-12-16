# Student User Manual — FinalSay

1. **Register & Select College**: Open `/register`, enter your display name, email, password (minimum 8 characters including letters and numbers), and choose your institution.
2. **Browse Official Notices**: Use `/notices` to search, filter by month, inspect official PDFs, or follow specific notices for updates.
3. **Verify a Notice (`/submit`)**:
   - Paste notice text OR upload a PDF/image (`PNG`, `JPEG`, `GIF`, `WEBP`, max 20 MB).
   - For uploaded documents, you can click **Extract & review text** to inspect and correct OCR text before comparison, or click **Compare this notice** directly.
4. **Read Results (`/result/:id`)**:
   - Review the verdict banner (`CONFIRMED`, `CONTRADICTED`, `PARTIALLY_SUPPORTED`, `NEEDS_MANUAL_VERIFICATION`, `NOT_FOUND`).
   - Inspect the **Detected factual differences** table and **Side-by-side text comparison** (with added/removed tokens highlighted).
   - Click **Download / Print report (PDF)** to save a print-ready verification report, or **Verify another notice** to start a new check.
5. **Alerts & Profile**: Subscribe to topic keywords on `/alerts`, view past checks on `/history`, and manage your display name, college, or password on `/profile`.
