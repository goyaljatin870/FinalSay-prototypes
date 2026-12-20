"""From backend run python -m pytest -v <path to this file>.
Tests local validation functions only. No network requests or real polls.
"""
from pathlib import Path
import runpy
import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
cron = runpy.run_path(str(SCRIPTS / "check-cron-poll-response.py"))["validate_cron_payload"]
gate = runpy.run_path(str(SCRIPTS / "verify-deploy-gate.py"))["validate_deploy_gate"]


@pytest.mark.parametrize("payload", [
    {"status": "busy"},
    {"status": "not_due"},
    {"status": "partial", "errors": 5},
    {"status": "ok"},
    {"status": "ok", "last_success_at": "2020-01-01T00:00:00Z"},
    {"status": "error"},
])
def test_cannot_prove_freshness(payload):
    assert cron(payload, max_age_seconds=3600), "No evidence of a fresh successful cycle"


def test_require_semantic_rejects_missing_model_evidence():
    errors = gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={"status": "ok", "model": "semantic", "available": True, "release_sha": "abc"},
        expected_sha="abc",
        require_semantic=True,
    )
    assert errors, "A mode label alone does not establish inference readiness"

def test_degraded_cycle_requires_time_and_coverage():
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    opts = dict(max_age_seconds=5400, now_utc=now, allow_degraded_slugs={"du"})
    payload = dict(status="partial", failed_sources=["du"], checked_sources=1, errors=1)
    assert cron(payload, **opts)
    payload["last_completed_at"] = now.isoformat()
    assert cron(payload, **opts)
    payload.update(checked_sources=2, last_success_at="2020-01-01T00:00:00Z")
    assert not cron(payload, **opts)
    assert cron(dict(status="not_due", failed_sources=["mumbai"], last_success_at=now.isoformat()), **opts)
    for checked in (True, "1", None, 0):
        assert cron(dict(status="ok", checked_sources=checked, last_success_at=now.isoformat()), **opts)


def test_missing_remote_targets_fail(monkeypatch):
    from finalsay.services import remote_sync

    monkeypatch.setattr(remote_sync, "_http_json", lambda *a, **kw: [])
    result = remote_sync.run_remote_sync(api_url="https://test.invalid", slugs=["mumbai"])
    assert result["had_errors"] and result["missing_sources"] == ["mumbai"]


def test_failed_snapshot_and_disabled_source(db_session):
    from finalsay.models import Institution, Notice
    from finalsay.schemas import SyncInstitutionBatchRequest as Batch
    from finalsay.services.ingestion import sync_institution_batch

    source = Institution(name="Mumbai", slug="mumbai", active=True, scrape_enabled=True,
                         scrape_type="mumbai_circulars")
    db_session.add(source)
    db_session.flush()
    notice = Notice(institution_id=source.id, kind="official", source_key="A",
                    redacted_text="Test", sha256="a"*64, is_current=True,
                    extraction_quality="extracted")
    db_session.add(notice)
    db_session.commit()
    for status in ("error", "partial"):
        result = sync_institution_batch(db_session, Batch(
            institution_slug="mumbai", status=status, error="timeout",
            snapshot_complete=True, snapshot_keys=["B"]))
        assert result["removed"] == 0 and notice.source_state == "active"
    source.scrape_enabled = False
    db_session.commit()
    with pytest.raises(ValueError):
        sync_institution_batch(db_session, Batch(institution_slug="mumbai"))


def test_stale_run_and_repeated_remote_failure(db_session, monkeypatch):
    import logging
    from datetime import datetime, timedelta, timezone
    from finalsay.config import get_settings
    from finalsay.models import Institution, ScrapeRun
    from finalsay.services import scrape_runtime as rt

    source = Institution(name="Mumbai", slug="mumbai", active=True, scrape_enabled=True,
                         scrape_type="mumbai_circulars")
    db_session.add(source)
    db_session.flush()
    old = datetime.now(timezone.utc) - timedelta(days=10)
    db_session.add(ScrapeRun(institution_id=source.id, status="ok", started_at=old,
                             completed_at=old, found=2, created=0, modified=0, unchanged=2))
    db_session.commit()
    assert rt.recompute_schedule_state_from_latest_runs(db_session, 3600)["last_success_at"] is None
    cfg = get_settings()
    monkeypatch.setattr(cfg, "remote_poller_url", "https://test.invalid")
    monkeypatch.setattr(cfg, "remote_poller_slugs", "mumbai")
    monkeypatch.setattr(cfg, "cron_secret", "test")
    monkeypatch.setattr(rt, "trigger_remote_poller_sync", lambda log: {"had_errors": True})
    for attempt in range(1, 4):
        summary = dict(errors=0, institutions=[], created=0, modified=0, skipped=0)
        state = rt.finish_poll(db_session, summary, None, 3600, logging.getLogger())
        assert state.status == "partial" and state.last_success_at is None
        assert state.failure_streak == attempt
        assert summary["failed_sources"] == ["mumbai"]
        assert (state.next_scheduled_at - state.last_completed_at).total_seconds() == rt._source_retry_delay(3600, attempt)


def test_azure_diagnostics_require_auth(client, monkeypatch):
    monkeypatch.setenv("CONTAINER_APP_NAME", "test")
    assert client.get("/api/health/details").status_code == 401


def test_duplicate_anchor_upgrade_rejected():
    from sqlalchemy import create_engine
    from finalsay.migrations import run_migrations

    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE anchor_block (id INTEGER PRIMARY KEY, "index" INTEGER)')
        conn.exec_driver_sql("INSERT INTO anchor_block VALUES (1,1),(2,1)")
    with pytest.raises(RuntimeError, match="Duplicate anchor"):
        run_migrations(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM anchor_block").scalar() == 2

def test_empty_manual_poll_does_not_advance_success(db_session):
    import logging
    from finalsay.services.scrape_runtime import record_schedule_result

    state = record_schedule_result(db_session, {"errors": 0, "institutions": []},
                                   None, 3600, logging.getLogger())
    assert state.status == "partial" and state.last_success_at is None
