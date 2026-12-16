"""Auth API: register, login (returns JWT), and me."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import logging
import secrets
import ssl

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from finalsay.auth import (
    authenticate_user,
    create_access_token,
    enforce_auth_rate_limit,
    enforce_login_account_rate_limit,
    get_current_user,
    hash_password,
    normalize_email_address,
    verify_password,
)
from finalsay.config import get_settings
from finalsay.db import get_db
from finalsay.models import (
    CategoryFollow,
    Institution,
    Notice,
    NoticeFollow,
    PasswordResetToken,
    User,
)
from finalsay.schemas import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ProfileUpdate,
    ResetPasswordRequest,
    StudentInstitutionUpdate,
    Token,
    UserOut,
    UserRegister,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger(__name__)


# Public self-registration always yields a student account. Privileged roles
# are provisioned by trusted operator tooling so anonymous callers cannot
# self-assign privilege and reach role-protected routes.
SELF_REGISTER_ROLE = "student"


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(enforce_auth_rate_limit)],
)
def register(payload: UserRegister, db: Session = Depends(get_db)) -> UserOut:
    email = normalize_email_address(str(payload.email))
    institution = None
    if payload.institution_id is not None:
        institution = db.get(Institution, payload.institution_id)
        if (
            institution is None
            or not institution.active
            or institution.scrape_type == "fixture"
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Select an active supported college.",
            )
    user = User(
        email=email,
        hashed_password=hash_password(payload.password),
        role=SELF_REGISTER_ROLE,
        display_name=(payload.display_name or "").strip() or None,
        institution_id=institution.id if institution else None,
    )
    try:
        existing = db.scalar(select(User).where(func.lower(User.email) == email))
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email already registered",
            )
        db.add(user)
        db.flush()
        response = UserOut.model_validate(user)
        db.commit()
        return response
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        # The pre-check gives a friendly response in the common case; the
        # unique constraint remains authoritative when requests race.
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        # Keep DB/driver details (which may contain query parameters) out of
        # both the response and logs.
        logger.error("Registration could not persist a user (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Registration is temporarily unavailable. Please try again.",
        ) from exc


@router.post(
    "/login",
    response_model=Token,
    dependencies=[Depends(enforce_auth_rate_limit)],
)
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> Token:
    """OAuth2 password-flow login. ``username`` is the email address."""
    try:
        email = normalize_email_address(form_data.username)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    enforce_login_account_rate_limit(email)
    user = authenticate_user(db, email, form_data.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_access_token(
        subject=user.id, role=user.role, token_version=user.token_version
    )
    return Token(access_token=token)


@router.post("/logout")
def logout(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, str]:
    """Revoke all active access tokens issued for the signed-in user."""
    current_user.token_version += 1
    db.commit()
    return {"message": "Logged out."}


@router.get("/me", response_model=UserOut)
def me(current_user: User = Depends(get_current_user)) -> User:
    return current_user


@router.patch("/me/institution", response_model=UserOut)
def update_student_institution(
    payload: StudentInstitutionUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    """Set or change the signed-in student's default college."""
    if current_user.role != SELF_REGISTER_ROLE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only student accounts have a personal college preference.",
        )
    institution = db.get(Institution, payload.institution_id)
    if (
        institution is None
        or not institution.active
        or institution.scrape_type == "fixture"
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Select an active supported college.",
        )
    prev_institution_id = current_user.institution_id
    current_user.institution_id = institution.id
    if prev_institution_id is not None and prev_institution_id != institution.id:
        _clear_other_institution_follows(db, current_user.id, institution.id)
    db.commit()
    db.refresh(current_user)
    return current_user


@router.patch("/me", response_model=UserOut)
def update_profile(
    payload: ProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    """Update the signed-in user's display name and (for students) college."""
    updates = payload.model_dump(exclude_unset=True)
    if "display_name" in updates:
        current_user.display_name = updates["display_name"]
    if "institution_id" in updates and updates["institution_id"] is not None:
        if current_user.role != SELF_REGISTER_ROLE:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only student accounts have a personal college preference.",
            )
        institution = db.get(Institution, updates["institution_id"])
        if (
            institution is None
            or not institution.active
            or institution.scrape_type == "fixture"
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Select an active supported college.",
            )
        prev_institution_id = current_user.institution_id
        current_user.institution_id = institution.id
        if prev_institution_id is not None and prev_institution_id != institution.id:
            _clear_other_institution_follows(db, current_user.id, institution.id)
    db.commit()
    db.refresh(current_user)
    return current_user


def _clear_other_institution_follows(
    db: Session, user_id: int, new_institution_id: int
) -> None:
    """Remove stale notice/category subscriptions tied to previously selected colleges."""
    other_notice_ids = select(Notice.id).where(
        Notice.institution_id.is_not(None),
        Notice.institution_id != new_institution_id,
    )
    db.execute(
        delete(NoticeFollow).where(
            NoticeFollow.user_id == user_id,
            NoticeFollow.notice_id.in_(other_notice_ids),
        )
    )
    db.execute(
        delete(CategoryFollow).where(
            CategoryFollow.user_id == user_id,
            CategoryFollow.institution_id != new_institution_id,
        )
    )


@router.post("/change-password", dependencies=[Depends(enforce_auth_rate_limit)])
def change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, str]:
    """Verify the current password and store a new hashed password."""
    if not verify_password(payload.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )
    current_user.hashed_password = hash_password(payload.new_password)
    current_user.token_version += 1
    db.commit()
    fresh_token = create_access_token(
        subject=current_user.id,
        role=current_user.role,
        token_version=current_user.token_version,
    )
    return {
        "message": "Password updated.",
        "access_token": fresh_token,
        "token_type": "bearer",
    }


def _hash_reset_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _send_reset_email(recipient: str, raw_token: str) -> bool:
    """Send password reset instructions via SMTP when configured."""
    settings = get_settings()
    if settings.offline or not settings.smtp_host:
        logger.warning("Password reset requested, but email delivery is not configured.")
        return False

    import smtplib
    from email.message import EmailMessage

    base_url = settings.public_app_url.rstrip("/")
    reset_link = f"{base_url}/reset-password?token={raw_token}"
    msg = EmailMessage()
    msg["Subject"] = "FinalSay Password Reset"
    msg["From"] = settings.smtp_from or settings.smtp_user or "noreply@finalsay.local"
    msg["To"] = recipient
    msg.set_content(
        f"Use the token or link below to reset your FinalSay password "
        f"(expires in {settings.password_reset_ttl_minutes} minutes):\n\n"
        f"{reset_link}\n\nToken: {raw_token}\n"
    )
    tls_context = ssl.create_default_context()
    try:
        smtp_cls = smtplib.SMTP_SSL if (settings.smtp_use_ssl or settings.smtp_port == 465) else smtplib.SMTP
        extra = {"context": tls_context} if smtp_cls is smtplib.SMTP_SSL else {}
        with smtp_cls(settings.smtp_host, settings.smtp_port, timeout=10, **extra) as client:
            if smtp_cls is smtplib.SMTP and settings.smtp_use_tls:
                client.starttls(context=tls_context)
            if settings.smtp_user and settings.smtp_password:
                client.login(settings.smtp_user, settings.smtp_password)
            client.send_message(msg)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to send password reset email (%s)", type(exc).__name__)
        return False


@router.get("/capabilities")
def auth_capabilities() -> dict[str, bool]:
    """Expose non-sensitive auth capability flags for the login and recovery UI."""
    settings = get_settings()
    email_configured = bool(
        settings.smtp_host
        and (settings.smtp_from or settings.smtp_user)
        and not settings.offline
    )
    return {"email_delivery_configured": email_configured}


@router.post(
    "/forgot-password",
    dependencies=[Depends(enforce_auth_rate_limit)],
)
def forgot_password(
    payload: ForgotPasswordRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Issue a short-lived hashed reset token without leaking user existence."""
    settings = get_settings()
    email = normalize_email_address(payload.email)
    user = db.scalar(
        select(User).where(func.lower(User.email) == email, User.active.is_(True))
    )
    if user is not None:
        now = datetime.now(timezone.utc)
        raw_token = secrets.token_urlsafe(32)
        smtp_configured = bool(settings.smtp_host and not settings.offline)
        if smtp_configured:
            if not _send_reset_email(user.email, raw_token):
                logger.warning("Password reset delivery failed; preserving prior usable token for user_id=%s", user.id)
                return {
                    "message": (
                        "If an active account matches that email, password reset instructions have been issued."
                    )
                }
        # Only invalidate prior unused tokens after delivery succeeds (or in local offline dev when no active token exists).
        db.execute(
            update(PasswordResetToken)
            .where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.used_at.is_(None),
            )
            .values(used_at=now)
        )
        reset_row = PasswordResetToken(
            user_id=user.id,
            token_hash=_hash_reset_token(raw_token),
            expires_at=now + timedelta(minutes=settings.password_reset_ttl_minutes),
        )
        db.add(reset_row)
        db.commit()
        logger.info("Password reset token generated for user_id=%s", user.id)

    if settings.offline or not settings.smtp_host:
        return {
            "message": (
                "Email delivery is not configured on this server. Contact an administrator if you cannot sign in."
            )
        }
    return {
        "message": (
            "If an active account matches that email, password reset instructions have been issued."
        )
    }


@router.post(
    "/reset-password",
    dependencies=[Depends(enforce_auth_rate_limit)],
)
def reset_password(
    payload: ResetPasswordRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Validate a single-use reset token and update the account password."""
    token_hash = _hash_reset_token(payload.token)
    reset_row = db.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
    )
    now = datetime.now(timezone.utc)
    if reset_row is None or reset_row.used_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or already used password reset token.",
        )
    expires_at = reset_row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password reset token has expired.",
        )
    user = db.get(User, reset_row.user_id)
    if user is None or not user.active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Account is unavailable for password reset.",
        )
    claimed = db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.id == reset_row.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    if (claimed.rowcount or 0) != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or already used password reset token.",
        )
    user.hashed_password = hash_password(payload.new_password)
    user.token_version += 1
    db.commit()
    return {"message": "Password has been reset. You can now log in."}
