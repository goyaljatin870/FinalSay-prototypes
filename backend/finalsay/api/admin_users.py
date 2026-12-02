"""Admin portal user management and live dashboard metrics."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from finalsay.auth import require_role
from finalsay.db import get_db
from finalsay.models import Institution, MerkleRoot, Notice, ReviewCase, User
from finalsay.schemas import (
    AdminStatsOut,
    AdminUserOut,
    AdminUserPage,
    AdminUserUpdate,
)

router = APIRouter(
    prefix="/api/admin",
    tags=["admin management"],
    dependencies=[Depends(require_role("admin"))],
)


@router.get("/stats", response_model=AdminStatsOut)
def admin_stats(db: Session = Depends(get_db)) -> AdminStatsOut:
    """Return real database counts across users, notices, review queue, and sources."""
    return AdminStatsOut(
        total_users=db.scalar(select(func.count(User.id))) or 0,
        total_students=db.scalar(select(func.count(User.id)).where(User.role == "student")) or 0,
        active_users=db.scalar(select(func.count(User.id)).where(User.active.is_(True))) or 0,
        total_official_notices=db.scalar(
            select(func.count(Notice.id)).where(
                Notice.kind == "official", Notice.is_current.is_(True)
            )
        )
        or 0,
        active_official_notices=db.scalar(
            select(func.count(Notice.id)).where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.admin_status == "active",
            )
        )
        or 0,
        flagged_official_notices=db.scalar(
            select(func.count(Notice.id)).where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.admin_status == "flagged",
            )
        )
        or 0,
        archived_official_notices=db.scalar(
            select(func.count(Notice.id)).where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.admin_status == "archived",
            )
        )
        or 0,
        rejected_official_notices=db.scalar(
            select(func.count(Notice.id)).where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.admin_status == "rejected",
            )
        )
        or 0,
        total_submissions=db.scalar(
            select(func.count(Notice.id)).where(Notice.kind == "submission")
        )
        or 0,
        open_review_cases=db.scalar(
            select(func.count(ReviewCase.id)).where(ReviewCase.status == "open")
        )
        or 0,
        active_sources=db.scalar(
            select(func.count(Institution.id)).where(
                Institution.active.is_(True),
                Institution.scrape_type != "fixture",
            )
        )
        or 0,
        poll_enabled_sources=db.scalar(
            select(func.count(Institution.id)).where(
                Institution.active.is_(True),
                Institution.scrape_enabled.is_(True),
                Institution.scrape_type != "fixture",
            )
        )
        or 0,
        total_merkle_roots=db.scalar(select(func.count(MerkleRoot.id))) or 0,
    )


@router.get("/users", response_model=AdminUserPage)
def list_users(
    q: str | None = Query(default=None, max_length=120),
    role: str | None = Query(default=None, pattern="^(student|reviewer|issuer|admin)$"),
    active: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
) -> AdminUserPage:
    """List and filter registered portal accounts."""
    query = select(User).options(joinedload(User.institution))
    if role is not None:
        query = query.where(User.role == role)
    if active is not None:
        query = query.where(User.active.is_(active))
    if q and q.strip():
        needle = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{needle}%"
        query = query.where(
            or_(
                User.email.ilike(pattern, escape="\\"),
                User.display_name.ilike(pattern, escape="\\"),
            )
        )
    count_query = select(func.count(User.id))
    if role is not None:
        count_query = count_query.where(User.role == role)
    if active is not None:
        count_query = count_query.where(User.active.is_(active))
    if q and q.strip():
        needle = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{needle}%"
        count_query = count_query.where(
            or_(
                User.email.ilike(pattern, escape="\\"),
                User.display_name.ilike(pattern, escape="\\"),
            )
        )
    total = db.scalar(count_query) or 0
    users = db.scalars(
        query.order_by(User.created_at.desc(), User.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = [
        AdminUserOut(
            id=u.id,
            email=u.email,
            role=u.role,
            display_name=u.display_name,
            institution_id=u.institution_id,
            institution_name=u.institution.name if u.institution else None,
            active=u.active,
            created_at=u.created_at,
        )
        for u in users
    ]
    return AdminUserPage(items=items, total=total, page=page, page_size=page_size)


@router.patch("/users/{user_id}", response_model=AdminUserOut)
def update_user(
    user_id: int,
    payload: AdminUserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
) -> AdminUserOut:
    """Activate/deactivate an account or adjust role with self-lockout protection."""
    target = db.scalar(
        select(User).options(joinedload(User.institution)).where(User.id == user_id)
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")

    updates = payload.model_dump(exclude_unset=True)
    if target.id == current_user.id:
        if updates.get("active") is False:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Administrators cannot deactivate their own active session account.",
            )
        if "role" in updates and updates["role"] != "admin":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Administrators cannot remove their own admin role.",
            )
    revoked = False
    if "active" in updates and updates["active"] is not None:
        if target.active and updates["active"] is False:
            revoked = True
        target.active = updates["active"]
    if "role" in updates and updates["role"] is not None:
        if updates["role"] != target.role:
            revoked = True
        target.role = updates["role"]
    if revoked:
        target.token_version += 1
    db.commit()
    db.refresh(target)
    return AdminUserOut(
        id=target.id,
        email=target.email,
        role=target.role,
        display_name=target.display_name,
        institution_id=target.institution_id,
        institution_name=target.institution.name if target.institution else None,
        active=target.active,
        created_at=target.created_at,
    )
