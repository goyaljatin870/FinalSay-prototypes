#!/usr/bin/env sh
set -e

case "${FINALSAY_DATABASE_URL:-sqlite:}" in
  sqlite:*)
    python -m finalsay.services.restore_seed || true
    ;;
esac

echo "==> Configuring selected official notice sources (if absent)..."
python -c "
from finalsay.db import SessionLocal, Base, engine
from finalsay.migrations import run_migrations
from finalsay.models import Institution
from finalsay.services.source_onboarding import onboard
from sqlalchemy import select, func
Base.metadata.create_all(bind=engine)
run_migrations(engine)
with SessionLocal() as db:
    live_count = db.scalar(select(func.count(Institution.id)).where(Institution.scrape_type != 'fixture')) or 0
if live_count == 0:
    onboard(apply=True)
"

PORT="${PORT:-8000}"
echo "==> Starting FinalSay backend on port ${PORT}..."
exec python -m uvicorn finalsay.main:app --host 0.0.0.0 --port "${PORT}"
