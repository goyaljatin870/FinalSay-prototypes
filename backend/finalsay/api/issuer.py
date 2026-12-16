"""Issuer API for granted institution publishing and official-notice ingestion."""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from finalsay.api.ingestion import build_institution_outputs
from finalsay.auth import require_role
from finalsay.db import get_db
from finalsay.models import Institution, IssuerMembership, Notice, User
from finalsay.schemas import InstitutionOut, IssuerPublishRequest, NoticeDetail
from finalsay.services import ingestion, provenance

router = APIRouter(prefix="/api/issuer", tags=["issuer"])


@router.get("/institutions", response_model=list[InstitutionOut])
def issuer_institutions(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("issuer")),
) -> list[dict]:
    """Return active non-fixture institutions this issuer has been granted with live counts."""
    sources = list(
        db.scalars(
            select(Institution)
            .join(IssuerMembership, IssuerMembership.institution_id == Institution.id)
            .where(
                IssuerMembership.user_id == current_user.id,
                IssuerMembership.active.is_(True),
                Institution.active.is_(True),
                Institution.scrape_type != "fixture",
            )
            .order_by(Institution.name)
        ).all()
    )
    return build_institution_outputs(db, sources)


@router.get("/published", response_model=list[NoticeDetail])
def list_published_notices(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("issuer")),
) -> list[Notice]:
    """Return recent current official notices belonging to institutions granted to this issuer."""
    inst_ids = list(
        db.scalars(
            select(IssuerMembership.institution_id)
            .join(Institution, Institution.id == IssuerMembership.institution_id)
            .where(
                IssuerMembership.user_id == current_user.id,
                IssuerMembership.active.is_(True),
                Institution.active.is_(True),
            )
        ).all()
    )
    if not inst_ids:
        return []
    return list(
        db.scalars(
            select(Notice)
            .where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.institution_id.in_(inst_ids),
            )
            .order_by(Notice.created_at.desc(), Notice.id.desc())
            .limit(40)
        ).all()
    )


@router.post("/publish", response_model=NoticeDetail, status_code=status.HTTP_201_CREATED)
def publish(
    payload: IssuerPublishRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("issuer")),
):
    institution: Institution | None = None
    if payload.institution_id is not None:
        institution = db.get(Institution, payload.institution_id)
    elif payload.institution_slug is not None:
        institution = db.scalar(
            select(Institution).where(Institution.slug == payload.institution_slug)
        )
    else:
        memberships = db.scalars(
            select(IssuerMembership)
            .options(joinedload(IssuerMembership.institution))
            .where(
                IssuerMembership.user_id == current_user.id,
                IssuerMembership.active.is_(True),
            )
        ).all()
        active_institutions = [
            grant.institution for grant in memberships if grant.institution.active
        ]
        if len(active_institutions) == 1:
            institution = active_institutions[0]
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="select an institution granted to this issuer",
            )

    if institution is None or not institution.active or institution.scrape_type == "fixture":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="active institution not found",
        )

    grant = db.scalar(
        select(IssuerMembership).where(
            IssuerMembership.user_id == current_user.id,
            IssuerMembership.institution_id == institution.id,
            IssuerMembership.active.is_(True),
        )
    )
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="issuer is not authorized for this institution",
        )

    effective_source_key = (
        payload.source_key
        if payload.source_key
        else (None if payload.source_url else f"issuer:{institution.slug}:{uuid4().hex[:12]}")
    )
    try:
        notice = ingestion.publish_official(
            db,
            text=payload.text,
            institution=institution,
            source_url=payload.source_url,
            source_key=effective_source_key,
            title=payload.title,
        )
        provenance.build_daily_merkle(db, notice.created_at.strftime("%Y-%m-%d"))
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Could not publish notice cleanly; retry or check source key uniqueness.",
        ) from exc
    db.refresh(notice)
    return notice
