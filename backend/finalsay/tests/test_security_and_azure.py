"""Security, profile/reset-password, upload validation, history IDOR, and Azure helper tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib

from fastapi.testclient import TestClient

from finalsay.config import get_settings
from finalsay.db import _make_engine
from finalsay.models import Institution, Notice, PasswordResetToken, User
from finalsay.services import azure_storage


def _register_and_login(
    client: TestClient,
    email: str,
    password: str,
    institution_id: int | None = None,
) -> str:
    reg = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "institution_id": institution_id},
    )
    assert reg.status_code == 201, reg.text
    login = client.post("/api/auth/login", data={"username": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()["access_token"]


def test_root_health_and_security_headers(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "strict-origin-when-cross-origin"


def test_profile_edit_change_password_and_reset_flow(client: TestClient, db_session):
    inst = Institution(name="Profile Univ", slug="profile-univ", scrape_type="generic_html", active=True)
    db_session.add(inst)
    db_session.commit()

    token = _register_and_login(client, "prof-student@example.com", "OldPass123!")
    headers = {"Authorization": f"Bearer {token}"}

    # Blank password / over-72-byte password validation
    assert (
        client.post(
            "/api/auth/register",
            json={"email": "blank@example.com", "password": "      "},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/auth/register",
            json={"email": "toolong@example.com", "password": "a" * 80},
        ).status_code
        == 422
    )

    # Profile update
    updated = client.patch(
        "/api/auth/me",
        json={"display_name": "Updated Student", "institution_id": inst.id},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["display_name"] == "Updated Student"
    assert updated.json()["institution_id"] == inst.id

    # Change password validates current password
    assert (
        client.post(
            "/api/auth/change-password",
            json={"current_password": "wrong-password", "new_password": "NewPass123!"},
            headers=headers,
        ).status_code
        == 400
    )
    changed = client.post(
        "/api/auth/change-password",
        json={"current_password": "OldPass123!", "new_password": "NewPass123!"},
        headers=headers,
    )
    assert changed.status_code == 200
    assert (
        client.post(
            "/api/auth/login",
            data={"username": "prof-student@example.com", "password": "NewPass123!"},
        ).status_code
        == 200
    )

    # Forgot password never leaks raw token or email existence
    forgot = client.post(
        "/api/auth/forgot-password",
        json={"email": "prof-student@example.com"},
    )
    assert forgot.status_code == 200
    assert "token" not in forgot.text.lower() or "instructions" in forgot.text.lower()
    unknown_forgot = client.post(
        "/api/auth/forgot-password",
        json={"email": "nobody@example.com"},
    )
    assert unknown_forgot.status_code == 200
    assert unknown_forgot.json() == forgot.json()

    # Reset password validates hashed single-use token & expiry
    user = db_session.query(User).filter(User.email == "prof-student@example.com").one()
    raw_token = "reset-token-example-1234567890"
    db_session.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
    )
    db_session.commit()

    reset_ok = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "ResetPass123!"},
    )
    assert reset_ok.status_code == 200
    # Reusing the same token must fail
    assert (
        client.post(
            "/api/auth/reset-password",
            json={"token": raw_token, "new_password": "AnotherPass123!"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/auth/login",
            data={"username": "prof-student@example.com", "password": "ResetPass123!"},
        ).status_code
        == 200
    )


def test_auth_rate_limiter_enforces_429(client: TestClient, monkeypatch):
    monkeypatch.setenv("FINALSAY_AUTH_RATE_LIMIT_MAX", "3")
    monkeypatch.setenv("FINALSAY_AUTH_RATE_LIMIT_WINDOW_SECONDS", "60")
    get_settings.cache_clear()
    try:
        for _ in range(3):
            resp = client.post(
                "/api/auth/login",
                data={"username": "missing@example.com", "password": "wrong"},
            )
            assert resp.status_code == 401
        blocked = client.post(
            "/api/auth/login",
            data={"username": "missing@example.com", "password": "wrong"},
        )
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
    finally:
        get_settings.cache_clear()


def test_spoofed_image_upload_and_history_isolation(client: TestClient, db_session):
    inst = Institution(name="History Univ", slug="history-univ", scrape_type="generic_html", active=True)
    db_session.add(inst)
    db_session.flush()
    db_session.add(
        Notice(
            kind="official",
            institution_id=inst.id,
            title="Hostel notice",
            redacted_text="Hostel allotment opens 1 Sept 2026.",
        )
    )
    db_session.commit()

    alice = _register_and_login(client, "alice-hist@example.com", "s3cret12", inst.id)
    bob = _register_and_login(client, "bob-hist@example.com", "s3cret12", inst.id)

    # Spoofed PNG containing HTML/script payload must be rejected cleanly (422)
    spoofed = client.post(
        "/api/ingest/submit",
        files={"file": ("evil.png", b"<script>alert(1)</script>", "image/png")},
        headers={"Authorization": f"Bearer {alice}"},
    )
    assert spoofed.status_code == 422

    # Valid submission appears only in Alice's history, never Bob's
    submitted = client.post(
        "/api/ingest/submit",
        data={"text": "Hostel allotment opens 1 Sept 2026."},
        headers={"Authorization": f"Bearer {alice}"},
    )
    assert submitted.status_code == 200
    sub_id = submitted.json()["submission_id"]

    alice_hist = client.get("/api/notices/student/history", headers={"Authorization": f"Bearer {alice}"})
    assert alice_hist.status_code == 200
    assert [item["submission_id"] for item in alice_hist.json()["items"]] == [sub_id]

    bob_hist = client.get("/api/notices/student/history", headers={"Authorization": f"Bearer {bob}"})
    assert bob_hist.status_code == 200
    assert bob_hist.json()["items"] == []


def test_azure_postgres_ssl_and_blob_upload_helper(monkeypatch):
    # SQLite unconfigured blob upload safely returns None
    monkeypatch.delenv("FINALSAY_AZURE_BLOB_CONNECTION_STRING", raising=False)
    get_settings.cache_clear()
    assert (
        azure_storage.upload_submission_artifact(
            submission_id=1,
            sha256_hex="a" * 64,
            content_type="application/pdf",
            payload=b"%PDF-1.4\n",
        )
        is None
    )

    # Verify Azure PostgreSQL host receives sslmode=require connect_arg
    captured: dict = {}

    def fake_create_engine(url, connect_args=None, **kwargs):
        captured["url"] = url
        captured["connect_args"] = connect_args
        return object()

    import finalsay.db as db_mod

    monkeypatch.setattr(db_mod, "create_engine", fake_create_engine)
    db_mod._make_engine("postgresql+psycopg2://u:p@myserver.postgres.database.azure.com:5432/finalsay")
    assert captured["connect_args"].get("sslmode") == "require"
    get_settings.cache_clear()
