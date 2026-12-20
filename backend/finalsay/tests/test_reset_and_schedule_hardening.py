"""Regression tests for delivery-aware password reset and schedule last_success_at."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from finalsay.api import auth as auth_api
from finalsay.models import PasswordResetToken, ScrapeScheduleState, User
from finalsay.services.scrape_runtime import record_schedule_result


def test_failed_smtp_delivery_preserves_prior_usable_reset_token(client, db_session, monkeypatch):
    from finalsay.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "offline", False)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.edu")

    user = db_session.query(User).filter(User.email == "student@finalsay.local").first()
    assert user is not None

    # First delivery succeeds -> token_1 is valid
    monkeypatch.setattr(auth_api, "_send_reset_email", lambda _r, _t: True)
    r1 = client.post("/api/auth/forgot-password", json={"email": user.email})
    assert r1.status_code == 200
    t1 = (
        db_session.query(PasswordResetToken)
        .filter(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .one()
    )

    # Second delivery fails (SMTP outage) -> token_1 MUST remain unused/valid
    monkeypatch.setattr(auth_api, "_send_reset_email", lambda _r, _t: False)
    r2 = client.post("/api/auth/forgot-password", json={"email": user.email})
    assert r2.status_code == 200
    db_session.expire_all()
    t1_after = db_session.get(PasswordResetToken, t1.id)
    assert t1_after is not None
    assert t1_after.used_at is None

    # Third delivery succeeds -> token_1 is invalidated and replaced by token_3
    monkeypatch.setattr(auth_api, "_send_reset_email", lambda _r, _t: True)
    r3 = client.post("/api/auth/forgot-password", json={"email": user.email})
    assert r3.status_code == 200
    db_session.expire_all()
    assert db_session.get(PasswordResetToken, t1.id).used_at is not None
    live_tokens = (
        db_session.query(PasswordResetToken)
        .filter(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .all()
    )
    assert len(live_tokens) == 1


def test_record_schedule_result_separates_last_completed_from_last_success(db_session):
    logger = logging.getLogger("finalsay.test.schedule")
    record_schedule_result(
        db_session,
        {"errors": 0, "institutions": [{"slug": "test-u", "status": "ok"}]},
        {"stored": 1, "errors": []},
        3600,
        logger,
    )
    db_session.commit()
    state = db_session.get(ScrapeScheduleState, 1)
    assert state is not None
    assert state.status == "ok"
    assert state.last_completed_at is not None
    assert state.last_success_at is not None
    first_success = state.last_success_at

    # Force a later partial failure: last_completed_at advances, last_success_at stays at first_success
    state.last_success_at = first_success - timedelta(hours=1)
    db_session.commit()
    prior_success = state.last_success_at

    record_schedule_result(
        db_session,
        {"errors": 1, "institutions": [{"name": "Test U", "error": "timeout"}]},
        {"stored": 0, "errors": []},
        3600,
        logger,
    )
    db_session.commit()
    db_session.refresh(state)
    assert state.status == "partial"
    assert state.last_success_at == prior_success
    assert state.last_completed_at >= prior_success
