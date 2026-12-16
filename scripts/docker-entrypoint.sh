#!/usr/bin/env sh
set -e

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

echo "==> Initializing FinalSay database and official notice sources..."
python - <<'PY'
import os
from sqlalchemy import func, select

db_url = os.environ.get("FINALSAY_DATABASE_URL", "sqlite:").strip()
if not db_url or db_url.startswith("sqlite:"):
    try:
        from finalsay.services.restore_seed import restore_if_needed
        restore_if_needed()
    except Exception as exc:
        print(f"==> Warning: Seed restore skipped: {exc}")

from finalsay.db import Base, SessionLocal, engine
from finalsay.migrations import initialize_database, migration_lock
from finalsay.models import Institution
from finalsay.services.source_onboarding import onboard
from finalsay.services.restore_seed import seed_official_corpus_if_empty

with migration_lock(engine):
    initialize_database(engine)
    with SessionLocal() as db:
        live_count = (
            db.scalar(
                select(func.count(Institution.id)).where(Institution.scrape_type != "fixture")
            )
            or 0
        )
    if live_count == 0:
        onboard(apply=True)

    with SessionLocal() as db:
        summary = seed_official_corpus_if_empty(db)
        if summary["inserted"]:
            print(f"==> Seeded {summary['inserted']} offline official notices into database.")
PY

export FINALSAY_SKIP_STARTUP_MIGRATIONS=1
PORT="${PORT:-8000}"
echo "==> Starting FinalSay backend on port ${PORT}..."
exec python -m uvicorn finalsay.main:app \
  --host 0.0.0.0 \
  --port "${PORT}"
