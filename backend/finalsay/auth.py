"""Authentication: password hashing (bcrypt), JWT HS256 issue/verify, role deps."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from threading import Lock
import time

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finalsay.config import get_settings
from finalsay.db import get_db
from finalsay.models import Notice, User
from finalsay.schemas import normalize_email_address

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# tokenUrl points at the login endpoint so /docs "Authorize" works.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=True)


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client+route."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._events[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                retry_after = max(1, int(window_seconds - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            # Prune expired keys opportunistically to keep memory bounded.
            if len(self._events) > 2048:
                stale = [k for k, q in self._events.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    del self._events[k]
            return True, 0

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


auth_rate_limiter = SlidingWindowRateLimiter()


def enforce_auth_rate_limit(request: Request) -> None:
    """Enforce bounded auth request rates per client IP and endpoint."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    # Only trust X-Forwarded-For when explicitly configured behind a reverse proxy.
    # Picking the Nth-from-right hop ignores attacker-prepended spoofed headers.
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
    key = f"{client_host}:{request.url.path}"
    allowed, retry_after = auth_rate_limiter.check(
        key,
        settings.auth_rate_limit_max,
        settings.auth_rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many authentication attempts. Please wait and try again.",
            headers={"Retry-After": str(retry_after)},
        )


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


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
    except (JWTError, ValueError, TypeError) as exc:  # noqa: PERF203
        raise credentials_error from exc

    user = db.get(User, user_id)
    if (
        user is None
        or not user.active
        or expected_tv != user.token_version
        or (payload.get("role") is not None and payload.get("role") != user.role)
    ):
        raise credentials_error
    return user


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
        return None
    user = db.scalar(
        select(User).where(func.lower(User.email) == normalized_email)
    )
    if user is None or not user.active or not verify_password(password, user.hashed_password):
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
