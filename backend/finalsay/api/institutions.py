"""Public institution choices for student registration and onboarding."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from finalsay.db import get_db
from finalsay.models import Institution, Notice, ScrapeRun
from finalsay.schemas import InstitutionChoiceOut

router = APIRouter(prefix="/api/institutions", tags=["institutions"])

_STALE_SYNC_AGE = timedelta(hours=24)


@router.get("", response_model=list[InstitutionChoiceOut])
def institution_choices(db: Session = Depends(get_db)) -> list[InstitutionChoiceOut]:
    """Return only public picker fields for active, non-fixture institutions."""
    rows = db.execute(
        select(Institution.id, Institution.name, func.count(Notice.id))
        .outerjoin(
            Notice,
            and_(
                Notice.institution_id == Institution.id,
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.admin_status == "active",
                Notice.source_state == "active",
            ),
        )
        .where(Institution.active.is_(True), Institution.scrape_type != "fixture")
        .group_by(Institution.id, Institution.name)
        .order_by(Institution.name)
    ).all()
    inst_ids = [institution_id for institution_id, _name, _count in rows]
    sync_by_inst: dict[int, datetime | None] = {}
    if inst_ids:
        sync_rows = db.execute(
            select(ScrapeRun.institution_id, func.max(ScrapeRun.completed_at))
            .where(
                ScrapeRun.institution_id.in_(inst_ids),
                ScrapeRun.status == "ok",
                ScrapeRun.completed_at.is_not(None),
            )
            .group_by(ScrapeRun.institution_id)
        ).all()
        sync_by_inst = {inst_id: completed_at for inst_id, completed_at in sync_rows}

    now = datetime.now(timezone.utc)
    result: list[InstitutionChoiceOut] = []
    for institution_id, name, notice_count in rows:
        last_sync = sync_by_inst.get(institution_id)
        if last_sync is not None and last_sync.tzinfo is None:
            last_sync = last_sync.replace(tzinfo=timezone.utc)
        is_stale = last_sync is None or (now - last_sync) > _STALE_SYNC_AGE
        result.append(
            InstitutionChoiceOut(
                id=institution_id,
                name=name,
                current_notice_count=notice_count,
                last_successful_sync_at=last_sync,
                is_stale=is_stale,
            )
        )
    return result
