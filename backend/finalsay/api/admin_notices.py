"""Admin review actions for automatically collected official notices."""

from __future__ import annotations

from datetime import datetime, timezone
import csv
import io
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from finalsay.auth import require_role
from finalsay.db import get_db
from finalsay.models import (
    BenchmarkPair,
    Institution,
    MerkleProof,
    Notice,
    NoticeFollow,
    RelationEdge,
    StudentNotification,
    User,
)
from finalsay.services import alerts, ingestion, provenance
from finalsay.schemas import (
    AdminNoticeBulkReview,
    AdminNoticeOut,
    AdminNoticePage,
    AdminNoticeReviewUpdate,
    AdminOfficialNoticeRevision,
    AdminOfficialNoticeWrite,
)

router = APIRouter(
    prefix="/api/admin/notices",
    tags=["admin notice review"],
    dependencies=[Depends(require_role("admin"))],
)


def _filtered_official_notices_query(
    institution_id: int | None,
    status_filter: str | None,
    q: str | None,
):
    query = select(Notice).where(Notice.kind == "official")
    if institution_id is not None:
        query = query.where(Notice.institution_id == institution_id)
    if status_filter is not None:
        query = query.where(Notice.admin_status == status_filter)
    if q and q.strip():
        needle = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{needle}%"
        query = query.where(
            or_(
                Notice.title.ilike(pattern, escape="\\"),
                Notice.issuer.ilike(pattern, escape="\\"),
                Notice.redacted_text.ilike(pattern, escape="\\"),
            )
        )
    return query


def _safe_csv_cell(value: object) -> str:
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{text}"
    return text


def _apply_admin_notice_sort(query, sort: str):
    if sort == "student":
        from finalsay.api.notices import student_feed_order

        return query.order_by(*student_feed_order())
    if sort == "oldest":
        return query.order_by(Notice.created_at.asc(), Notice.id.asc())
    if sort == "title_asc":
        return query.order_by(Notice.title.asc().nullslast(), Notice.id.desc())
    return query.order_by(Notice.created_at.desc(), Notice.id.desc())


@router.get("", response_model=AdminNoticePage)
def list_admin_notices(
    institution_id: int | None = Query(default=None, ge=1),
    status: str | None = Query(default=None, pattern="^(active|flagged|archived|rejected)$"),
    q: str | None = Query(default=None, max_length=120),
    sort: str = Query(default="newest", pattern="^(newest|oldest|title_asc|student)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> AdminNoticePage:
    query = _filtered_official_notices_query(institution_id, status, q)
    if sort == "student":
        query = query.where(Notice.is_current.is_(True), Notice.source_state == "active",
                            Notice.admin_status == "active")
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    ordered = _apply_admin_notice_sort(query, sort)
    notices = db.scalars(ordered.offset((page - 1) * page_size).limit(page_size)).all()
    return AdminNoticePage(
        items=[AdminNoticeOut.model_validate(notice) for notice in notices],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/export")
def export_admin_notices_csv(
    institution_id: int | None = Query(default=None, ge=1),
    status: str | None = Query(default=None, pattern="^(active|flagged|archived|rejected)$"),
    q: str | None = Query(default=None, max_length=120),
    sort: str = Query(default="newest", pattern="^(newest|oldest|title_asc|student)$"),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream all filtered official notices to sanitized CSV (formula-injection safe)."""
    query = _filtered_official_notices_query(institution_id, status, q)
    if sort == "student":
        query = query.where(Notice.is_current.is_(True), Notice.source_state == "active",
                            Notice.admin_status == "active")
    ordered = _apply_admin_notice_sort(query, sort)

    def _generate():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "id",
            "institution_id",
            "title",
            "admin_status",
            "source_state",
            "published_date",
            "source_url",
            "version_no",
            "is_current",
            "sha256",
        ])
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)

        offset = 0
        batch_size = 500
        while True:
            batch = db.scalars(ordered.offset(offset).limit(batch_size)).all()
            if not batch:
                break
            for n in batch:
                writer.writerow([
                    n.id,
                    n.institution_id or "",
                    _safe_csv_cell(n.title),
                    _safe_csv_cell(n.admin_status),
                    _safe_csv_cell(n.source_state),
                    _safe_csv_cell(n.published_date),
                    _safe_csv_cell(n.source_url),
                    n.version_no,
                    n.is_current,
                    _safe_csv_cell(n.sha256),
                ])
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)
            if len(batch) < batch_size:
                break
            offset += batch_size

    return StreamingResponse(
        _generate(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="finalsay-official-notices.csv"'},
    )


@router.post("", response_model=AdminNoticeOut, status_code=201)
def create_admin_notice(
    payload: AdminOfficialNoticeWrite,
    db: Session = Depends(get_db),
    _current_user: User = Depends(require_role("admin")),
) -> Notice:
    institution = db.get(Institution, payload.institution_id)
    if institution is None or not institution.active or institution.scrape_type == "fixture":
        raise HTTPException(status_code=404, detail="active supported institution not found")
    try:
        notice = ingestion.publish_official(
            db,
            text=payload.text,
            institution=institution,
            source_url=payload.source_url,
            source_key=f"admin:{institution.slug}:{uuid4().hex}",
            title=payload.title,
            published_date=payload.published_date,
        )
        provenance.build_daily_merkle(db, notice.created_at.strftime("%Y-%m-%d"))
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="notice conflict") from exc
    db.refresh(notice)
    return notice


@router.put("/{notice_id}/content", response_model=AdminNoticeOut)
def revise_admin_notice(
    notice_id: int,
    payload: AdminOfficialNoticeRevision,
    db: Session = Depends(get_db),
    _current_user: User = Depends(require_role("admin")),
) -> Notice:
    notice = db.scalar(
        select(Notice)
        .options(joinedload(Notice.institution))
        .where(
            Notice.id == notice_id,
            Notice.kind == "official",
            Notice.is_current.is_(True),
        )
    )
    if notice is None:
        raise HTTPException(status_code=404, detail="current official notice not found")
    try:
        revised = ingestion.revise_official(
            db,
            notice=notice,
            text=payload.text,
            title=payload.title,
            source_url=payload.source_url,
            published_date=payload.published_date,
        )
        provenance.build_daily_merkle(db, revised.created_at.strftime("%Y-%m-%d"))
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise
    db.refresh(revised)
    return revised


@router.patch("/{notice_id}/review", response_model=AdminNoticeOut)
def review_notice(
    notice_id: int,
    payload: AdminNoticeReviewUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
) -> Notice:
    notice = db.get(Notice, notice_id)
    if notice is None or notice.kind != "official":
        raise HTTPException(status_code=404, detail="official notice not found")
    previous_status = notice.admin_status
    notice.admin_status = payload.status
    notice.admin_review_note = payload.note.strip() if payload.note else None
    notice.admin_reviewed_at = datetime.now(timezone.utc)
    notice.admin_reviewed_by = current_user.id
    if notice.is_current and previous_status != payload.status:
        alerts.notify_review_status_change(db, notice, previous_status, payload.status)
    db.commit()
    from finalsay.services.retrieval_index import invalidate_institution_index
    invalidate_institution_index(notice.institution_id)
    db.refresh(notice)
    return notice


@router.post("/bulk-review")
def bulk_review_notices(
    payload: AdminNoticeBulkReview,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
) -> dict[str, int]:
    """Update review status for multiple official notices in a single transaction."""
    notices = db.scalars(
        select(Notice).where(
            Notice.id.in_(payload.notice_ids),
            Notice.kind == "official",
        )
    ).all()
    if not notices:
        raise HTTPException(status_code=404, detail="no matching official notices found")
    now = datetime.now(timezone.utc)
    note_set = "note" in payload.model_fields_set
    note_val = payload.note.strip() if payload.note else None
    updated = 0
    for notice in notices:
        prev = notice.admin_status
        notice.admin_status = payload.status
        if note_set:
            notice.admin_review_note = note_val
        notice.admin_reviewed_at = now
        notice.admin_reviewed_by = current_user.id
        if notice.is_current and prev != payload.status:
            alerts.notify_review_status_change(db, notice, prev, payload.status)
        updated += 1
    db.commit()
    from finalsay.services.retrieval_index import invalidate_institution_index
    invalidate_institution_index()
    return {"updated": updated}


@router.post("/import-corpus")
def import_offline_official_corpus(
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Idempotently load bundled offline official notices without modifying existing rows or users."""
    from finalsay.services.restore_seed import import_official_corpus

    result = import_official_corpus(db)
    if result.get("inserted", 0) > 0:
        provenance.build_all_missing_roots(db)
        db.commit()
        from finalsay.services.retrieval_index import invalidate_institution_index
        invalidate_institution_index()
    return result


@router.delete("/{notice_id}")
def delete_admin_notice(
    notice_id: int,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Delete an unreferenced official notice; reject deletion if anchored or linked."""
    notice = db.get(Notice, notice_id)
    if notice is None or notice.kind != "official":
        raise HTTPException(status_code=404, detail="official notice not found")
    edge_refs = db.scalar(
        select(func.count(RelationEdge.id)).where(
            or_(
                RelationEdge.src_notice_id == notice_id,
                RelationEdge.dst_notice_id == notice_id,
            )
        )
    ) or 0
    merkle_refs = db.scalar(
        select(func.count(MerkleProof.id)).where(MerkleProof.notice_id == notice_id)
    ) or 0
    benchmark_refs = db.scalar(
        select(func.count(BenchmarkPair.id)).where(
            or_(
                BenchmarkPair.submission_id == notice_id,
                BenchmarkPair.official_id == notice_id,
            )
        )
    ) or 0
    version_refs = db.scalar(
        select(func.count(Notice.id)).where(Notice.previous_version_id == notice_id)
    ) or 0
    if edge_refs > 0 or merkle_refs > 0 or benchmark_refs > 0 or version_refs > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Notice is referenced by comparison audit edges, versions, or Merkle provenance; archive or reject it instead.",
        )
    if notice.is_current and notice.previous_version_id is not None:
        prev_notice = db.get(Notice, notice.previous_version_id)
        if prev_notice is not None:
            prev_notice.is_current = True
    db.query(NoticeFollow).filter(NoticeFollow.notice_id == notice_id).delete()
    db.query(StudentNotification).filter(
        or_(
            StudentNotification.notice_id == notice_id,
            StudentNotification.previous_notice_id == notice_id,
        )
    ).delete(synchronize_session=False)
    inst_id = notice.institution_id
    db.delete(notice)
    db.commit()
    from finalsay.services.retrieval_index import invalidate_institution_index
    invalidate_institution_index(inst_id)
    return {"status": "deleted", "message": f"Official notice #{notice_id} deleted."}
