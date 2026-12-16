"""Phase 3 dependency, JWT/bcrypt migration, account recovery, and config consistency tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path

from fastapi.testclient import TestClient
import jwt
import pytest

from finalsay.auth import (
    create_access_token,
    decode_token,
    hash_password,
    verify_password,
)
from finalsay.config import Settings, get_settings
from finalsay.models import PasswordResetToken


def test_no_python_jose_or_passlib_in_backend_source():
    root = Path(__file__).resolve().parents[1]
    for py_file in root.rglob("*.py"):
        if py_file.name == "test_phase3_auth_and_deps.py":
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        assert "from jose" not in text and "import jose" not in text, f"Found jose in {py_file}"
        assert "from passlib" not in text and "import passlib" not in text, f"Found passlib in {py_file}"


def test_direct_bcrypt_handles_72_bytes_and_legacy_hashes():
    long_pw = "A" * 70 + "BCDEFGHIJK"
    hashed = hash_password(long_pw)
    assert hashed.startswith("$2")
    assert verify_password(long_pw, hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("anything", "not-a-valid-bcrypt-hash") is False


def test_pyjwt_hs256_claims_and_expiry():
    token = create_access_token("42", "student", token_version=3)
    claims = decode_token(token)
    assert claims["sub"] == "42"
    assert claims["role"] == "student"
    assert claims["tv"] == 3
    assert "exp" in claims and "iat" in claims

    settings = get_settings()
    expired = jwt.encode(
        {
            "sub": "42",
            "role": "student",
            "tv": 3,
            "exp": datetime.now(timezone.utc) - timedelta(minutes=5),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(expired)


def test_password_reset_single_use_expiry_and_session_revocation(client: TestClient, make_user, db_session):
    user = make_user("recover@example.com", "OldPass123!", "student")
    login_before = client.post(
        "/api/auth/login",
        data={"username": "recover@example.com", "password": "OldPass123!"},
    )
    assert login_before.status_code == 200
    old_token = login_before.json()["access_token"]

    raw_token = "phase3-reset-token-123456"
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    db_session.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=now + timedelta(minutes=15),
        )
    )
    db_session.commit()

    reset_resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "NewStrongPass456!"},
    )
    assert reset_resp.status_code == 200, reset_resp.text

    # Old session JWT must be revoked because token_version incremented
    me_old = client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"})
    assert me_old.status_code == 401

    # Reusing the same reset token must fail
    reuse_resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "AnotherPass789!"},
    )
    assert reuse_resp.status_code == 400

    # New password works
    login_after = client.post(
        "/api/auth/login",
        data={"username": "recover@example.com", "password": "NewStrongPass456!"},
    )
    assert login_after.status_code == 200


def test_production_config_consistency_guards():
    with pytest.raises(ValueError, match="FINALSAY_JWT_SECRET"):
        Settings(
            environment="production",
            jwt_secret="short",
            database_url="postgresql+psycopg2://u:p@db.example.com:5432/finalsay",
            cors_origins="https://app.example.com",
            public_app_url="https://app.example.com",
            comparison_model="semantic",
            scrape_interval_seconds=3600,
        )

    with pytest.raises(ValueError, match="mock"):
        Settings(
            environment="production",
            jwt_secret="x" * 32,
            database_url="postgresql+psycopg2://u:p@db.example.com:5432/finalsay",
            cors_origins="https://app.example.com",
            public_app_url="https://app.example.com",
            comparison_model="mock",
            scrape_interval_seconds=3600,
        )
