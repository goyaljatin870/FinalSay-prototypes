# Demonstration Guide — FinalSay

## 1. Local Startup
Backend:
```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn finalsay.main:app --host 127.0.0.1 --port 8000
```
Frontend:
```powershell
cd apps/web
npm run dev
```
Open `http://127.0.0.1:5173`. Demo credentials (in development mode only):
- Student: `student@finalsay.local` / `Student123!`
- Admin: `admin@finalsay.local` / `Admin123!`

## 2. Live Demonstration Walkthrough
1. **Landing & Auth**: Show the `/` landing overview, log in as Student (or register a new account), and show college selection.
2. **Genuine Notice**: Copy an official notice from `/notices` -> paste in `/submit` -> click **Compare this notice** -> show `CONFIRMED` verdict and **Download / Print report (PDF)**.
3. **Modified Notice Detection**: Take the same notice, change the exam date (e.g., `15 March 2026` -> `18 March 2026`) or fee (`Rs. 500` -> `Rs. 5000`) -> submit -> show `CONTRADICTED` verdict, **Detected factual differences** table, and **Side-by-side text comparison** highlights.
4. **OCR Preview & Edit**: Upload a sample notice image or PDF on `/submit` -> show image preview -> click **Extract & review text** -> edit extracted text -> submit.
5. **Admin Portal & Sync**: Log in as Admin -> show `/admin/dashboard` live stats & recent activity -> `/admin/sources` synchronization status -> `/admin/notices` search/export -> `/admin/provenance` Merkle root build.
