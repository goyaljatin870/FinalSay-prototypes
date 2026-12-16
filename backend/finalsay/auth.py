"""Authentication: password hashing (bcrypt), JWT HS256 issue/verify, role deps."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from threading import Lock
import time

import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
import jwt
from jwt import InvalidTokenError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from finalsay.config import get_settings
from finalsay.db import SessionLocal, engine, get_db
from finalsay.models import AuthRateLimitEvent, Notice, User
from finalsay.schemas import normalize_email_address

_DUMMY_BCRYPT_HASH = bcrypt.hashpw(b"finalsay-dummy-timing-guard", bcrypt.gensalt()).decode("utf-8")

# tokenUrl points at the login endpoint so /docs "Authorize" works.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=True)


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client+route."""

    _MAX_KEYS = 4096

    def __init__(self) -> None:
        self._lock = Lock()
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            if len(self._events) > 2048:
                stale = [k for k, q in self._events.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    del self._events[k]
                if len(self._events) >= self._MAX_KEYS:
                    # Evict oldest least-recent keys to cap memory under distributed floods.
                    oldest = sorted(
                        self._events.items(),
                        key=lambda kv: kv[1][-1] if kv[1] else 0.0,
                    )[: len(self._events) - self._MAX_KEYS + 64]
                    for k, _q in oldest:
                        self._events.pop(k, None)
            bucket = self._events[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                retry_after = max(1, int(window_seconds - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


auth_rate_limiter = SlidingWindowRateLimiter()


def _check_shared_postgres_rate_limit(
    key: str, max_requests: int, window_seconds: int
) -> tuple[bool, int] | None:
    """Use PostgreSQL sliding-window table on Postgres deployments so multiple replicas share limits."""
    if engine.dialect.name != "postgresql":
        return None
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=window_seconds)
    try:
        with SessionLocal() as db:
            db.execute(delete(AuthRateLimitEvent).where(AuthRateLimitEvent.created_at <= cutoff))
            recent = db.scalars(
                select(AuthRateLimitEvent.created_at)
                .where(
                    AuthRateLimitEvent.bucket_key == key,
                    AuthRateLimitEvent.created_at > cutoff,
                )
                .order_by(AuthRateLimitEvent.created_at.asc())
            ).all()
            if len(recent) >= max_requests:
                oldest = recent[0]
                if oldest.tzinfo is None:
                    oldest = oldest.replace(tzinfo=timezone.utc)
                retry_after = max(1, int(window_seconds - (now - oldest).total_seconds()) + 1)
                db.commit()
                return False, retry_after
            db.add(AuthRateLimitEvent(bucket_key=key, created_at=now))
            db.commit()
            return True, 0
    except Exception:
        return None


def _client_ip_from_request(request: Request) -> str:
    settings = get_settings()
    client_host = request.client.host if request.client else "local"
    if settings.trust_proxy_headers:
        forwarded_chain = [
            part.strip()
            for part in request.headers.get("x-forwarded-for", "").split(",")
            if part.strip()
        ]
        if forwarded_chain:
            idx = max(0, len(forwarded_chain) - settings.trusted_proxy_hops)
            client_host = forwarded_chain[idx]
    return client_host


def enforce_rate_limit_key(key: str, max_requests: int, window_seconds: int, detail: str) -> None:
    shared = _check_shared_postgres_rate_limit(key, max_requests, window_seconds)
    allowed, retry_after = (
        shared
        if shared is not None
        else auth_rate_limiter.check(key, max_requests, window_seconds)
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )


def enforce_auth_rate_limit(request: Request) -> None:
    """Enforce bounded auth request rates per client IP and endpoint."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    client_host = _client_ip_from_request(request)
    key = f"{client_host}:{request.url.path}"
    enforce_rate_limit_key(
        key,
        settings.auth_rate_limit_max,
        settings.auth_rate_limit_window_seconds,
        "Too many authentication attempts. Please wait and try again.",
    )


def enforce_login_account_rate_limit(email: str) -> None:
    """Enforce per-account brute-force ceiling independent of source IP."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    try:
        normalized = normalize_email_address(email)
    except ValueError:
        return
    enforce_rate_limit_key(
        f"acct:{normalized}",
        max(settings.auth_rate_limit_max, 20),
        settings.auth_rate_limit_window_seconds,
        "Too many authentication attempts for this account. Please wait and try again.",
    )


def _bcrypt_secret_bytes(password: str) -> bytes:
    encoded = (password or "").encode("utf-8")
    return encoded[:72] if len(encoded) > 72 else encoded


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_bcrypt_secret_bytes(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(_bcrypt_secret_bytes(plain), hashed.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(
    subject: str,
    role: str,
    *,
    token_version: int = 1,
) -> str:
    """Issue an HS256 JWT for the given user id, role, and revocation version."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(subject),
        "role": role,
        "tv": int(token_version),
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expires_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> dict:
    settings = get_settings()
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Resolve the current user from a bearer token or raise 401."""
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_token(token)
        subject = payload.get("sub")
        if subject is None or isinstance(subject, bool):
            raise credentials_error
        user_id = int(subject)
        if user_id <= 0:
            raise credentials_error
        token_tv = payload.get("tv")
        if token_tv is None or isinstance(token_tv, bool):
            raise credentials_error
        expected_tv = int(token_tv)
    except (InvalidTokenError, ValueError, TypeError) as exc:  # noqa: PERF203
        raise credentials_error from exc

    user = db.get(User, user_id)
    if (
        user is None
        or not user.active
        or expected_tv != user.token_version
        or payload.get("role") != user.role
    ):
        raise credentials_error
    return user


def enforce_heavy_rate_limit(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> None:
    """Bound expensive OCR / ML inference requests per authenticated user."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    enforce_rate_limit_key(
        f"heavy:u{current_user.id}:{request.url.path}",
        max(settings.auth_rate_limit_max, 30),
        settings.auth_rate_limit_window_seconds,
        "Too many verification requests submitted in a short window. Please wait a moment and try again.",
    )


def require_role(*roles: str):
    """Return a dependency enforcing that the current user has one of ``roles``."""

    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role",
            )
        return current_user

    return dependency


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    try:
        normalized_email = normalize_email_address(email)
    except ValueError:
        verify_password(password, _DUMMY_BCRYPT_HASH)
        return None
    user = db.scalar(
        select(User).where(func.lower(User.email) == normalized_email)
    )
    if user is None:
        verify_password(password, _DUMMY_BCRYPT_HASH)
        return None
    if not user.active or not verify_password(password, user.hashed_password):
        return None
    return user


def ensure_notice_access(notice: Notice, user: User) -> None:
    """Prevent unauthorized users from reading private submissions or moderated notices."""
    if notice.kind == "submission" and user.role not in {"admin", "reviewer"}:
        if notice.submitted_by != user.id:
            raise HTTPException(status_code=404, detail="notice not found")
    elif notice.kind == "official" and user.role != "admin":
        if notice.admin_status in {"rejected", "flagged", "archived"}:
            raise HTTPException(status_code=404, detail="notice not found")
        if user.role == "student" and user.institution_id is not None and notice.institution_id != user.institution_id:
            raise HTTPException(status_code=404, detail="notice not found")
    elif notice.kind not in {"official", "submission"} and user.role != "admin":
        raise HTTPException(status_code=404, detail="notice not found")
