from __future__ import annotations

import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from threading import Event

from finalsay.models import Institution, ScrapeRun, ScrapeScheduleState
from finalsay.services import scrape_runtime


class _FakeSession:
    def __init__(self):
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.rows = {}

    def get(self, model, key):
        return self.rows.get((model, key))

    def add(self, item):
        if isinstance(item, ScrapeScheduleState):
            self.rows[(ScrapeScheduleState, item.id)] = item

    def flush(self):
        pass

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def test_sqlite_scrape_slot_serializes_separate_processes():
    assert scrape_runtime.engine.dialect.name == "sqlite"
    assert scrape_runtime.acquire_scrape_slot() is True
    script = (
        "from finalsay.services.scrape_runtime import acquire_scrape_slot, release_scrape_slot; "
        "ok = acquire_scrape_slot(); print(ok); "
        "release_scrape_slot() if ok else None"
    )
    try:
        blocked = subprocess.run(
            [sys.executable, "-c", script],
            check=True,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )
        assert blocked.stdout.strip() == "False"
    finally:
        scrape_runtime.release_scrape_slot()

    released = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    assert released.stdout.strip() == "True"


def test_extraction_failure_is_persisted_on_latest_source_run(db_session):
    institution = Institution(
        name="Official Source University",
        slug="official-source-university",
        source_url="https://vtu.ac.in/",
        scrape_type="vtu_examination",
        scrape_enabled=True,
        active=True,
    )
    db_session.add(institution)
    db_session.flush()
    run = ScrapeRun(
        institution_id=institution.id,
        status="ok",
        found=1,
        created=1,
        modified=0,
        unchanged=0,
    )
    db_session.add(run)
    db_session.commit()

    scrape_runtime._persist_document_extraction_errors(
        db_session,
        {
            "institutions": [
                {
                    "institution_id": institution.id,
                    "slug": institution.slug,
                    "errors": ["notice 12: PdfStreamError: corrupt PDF"],
                }
            ]
        },
        logging.getLogger("test-scraper"),
    )
    db_session.commit()

    assert run.status == "partial"
    assert "document extraction errors: notice 12: PdfStreamError" in run.error


def test_scheduler_persists_a_cycle_and_releases_the_shared_slot(monkeypatch):
    stop = Event()
    session = _FakeSession()
    calls = []

    monkeypatch.setattr(scrape_runtime, "SessionLocal", lambda: session)

    def fake_fetch(db, **kwargs):
        calls.append(db)
        assert kwargs == {
            "include_fixtures": False,
            "commit_each_source": True,
        }
        stop.set()
        return {"created": 2, "modified": 1, "skipped": 4, "errors": 0}

    def fake_refresh(db, *, per_institution):
        assert per_institution == 2
        assert db is session
        return {"stored": 1, "errors": []}

    monkeypatch.setattr(scrape_runtime, "fetch_all", fake_fetch)
    monkeypatch.setattr(
        scrape_runtime, "refresh_unknown_document_extractions", fake_refresh
    )
    scrape_runtime.scheduled_scrape_loop(stop, 1, logging.getLogger("test-scraper"))

    assert calls == [session]
    assert session.committed is True
    assert session.rolled_back is False
    assert session.closed is True
    assert scrape_runtime.acquire_scrape_slot() is True
    scrape_runtime.release_scrape_slot()


def test_scheduler_waits_for_persisted_due_time_after_restart(monkeypatch):
    class StopAfterWait:
        def __init__(self):
            self.delays = []

        def is_set(self):
            return False

        def wait(self, timeout):
            self.delays.append(timeout)
            return True

    session = _FakeSession()
    due = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=30)
    state = ScrapeScheduleState(id=1, status="ok", next_scheduled_at=due)
    session.add(state)
    monkeypatch.setattr(scrape_runtime, "SessionLocal", lambda: session)
    stop = StopAfterWait()

    assert scrape_runtime._wait_until_next_poll(stop, 3_600) is True
    assert stop.delays == [60]
    assert state.next_scheduled_at == due


def test_interrupted_running_schedule_is_due_for_recovery(monkeypatch):
    session = _FakeSession()
    state = ScrapeScheduleState(
        id=1,
        status="running",
        next_scheduled_at=datetime.now(timezone.utc).replace(tzinfo=None)
        + timedelta(hours=1),
    )
    session.add(state)
    monkeypatch.setattr(scrape_runtime, "SessionLocal", lambda: session)

    assert scrape_runtime._wait_until_next_poll(Event(), 3_600) is False


def test_scheduler_retries_failed_source_cycle_before_normal_interval(monkeypatch):
    class StopAfterWait:
        def __init__(self):
            self.delays = []

        def is_set(self):
            return False

        def wait(self, timeout):
            self.delays.append(timeout)
            return True

    stop = StopAfterWait()
    session = _FakeSession()
    monkeypatch.setattr(scrape_runtime, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        scrape_runtime,
        "fetch_all",
        lambda _db, **_kwargs: {
            "created": 0,
            "modified": 0,
            "skipped": 0,
            "errors": 1,
            "institutions": [
                {"slug": "vtu", "error": "SourceFetchError: request failed: DNS temporarily unavailable"}
            ],
        },
    )
    monkeypatch.setattr(
        scrape_runtime,
        "refresh_unknown_document_extractions",
        lambda _db, *, per_institution: {"stored": 0, "errors": []},
    )

    scrape_runtime.scheduled_scrape_loop(
        stop, 7_200, logging.getLogger("test-scraper-retry")
    )

    # The scheduler checks for persisted Admin interval changes at least once
    # per minute while keeping the retry deadline at its configured delay.
    assert stop.delays == [60]
    assert session.committed is True
    assert session.closed is True


def test_scheduler_retries_soon_after_another_poller_releases_lock(monkeypatch):
    class StopAfterWait:
        def __init__(self):
            self.delays = []

        def is_set(self):
            return False

        def wait(self, timeout):
            self.delays.append(timeout)
            return True

    stop = StopAfterWait()
    monkeypatch.setattr(scrape_runtime, "acquire_scrape_slot", lambda: False)

    scrape_runtime.scheduled_scrape_loop(
        stop, 7_200, logging.getLogger("test-scraper-contention")
    )

    assert stop.delays == [60]


def test_scheduler_keeps_normal_interval_for_expected_partial_results(monkeypatch):
    class StopAfterWait:
        def __init__(self):
            self.delays = []

        def is_set(self):
            return False

        def wait(self, timeout):
            self.delays.append(timeout)
            return True

    stop = StopAfterWait()
    session = _FakeSession()
    monkeypatch.setattr(scrape_runtime, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        scrape_runtime,
        "fetch_all",
        lambda _db, **_kwargs: {
            "created": 0,
            "modified": 0,
            "skipped": 90,
            "errors": 1,
            "institutions": [
                {"slug": "delhi", "error": "attachment is hosted outside the institution allowlist"},
                {"slug": "mumbai", "status": "ok", "error": None},
            ],
        },
    )
    monkeypatch.setattr(
        scrape_runtime,
        "refresh_unknown_document_extractions",
        lambda _db, *, per_institution: {"stored": 0, "errors": []},
    )

    scrape_runtime.scheduled_scrape_loop(
        stop, 7_200, logging.getLogger("test-scraper-partial")
    )

    assert stop.delays == [60]
    assert session.committed is True
    assert session.closed is True


def test_source_retry_delay_exponentially_increases_and_caps():
    assert [
        scrape_runtime._source_retry_delay(7_200, streak)
        for streak in range(1, 7)
    ] == [300, 600, 1_200, 2_400, 3_600, 3_600]
    assert scrape_runtime._source_retry_delay(60, 1) == 60


class _FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class _FakePostgresConnection:
    def __init__(self, results):
        self.results = iter(results)
        self.statements = []
        self.committed = 0
        self.closed = False

    def execute(self, statement, _params=None):
        self.statements.append(str(statement))
        return _FakeResult(next(self.results))

    def commit(self):
        self.committed += 1

    def close(self):
        self.closed = True


class _FakePostgresEngine:
    class dialect:
        name = "postgresql"

    def __init__(self, connection=None, error=None):
        self.connection = connection
        self.error = error

    def connect(self):
        if self.error:
            raise self.error
        return self.connection


def test_postgres_scrape_slot_uses_and_releases_database_advisory_lock(monkeypatch):
    connection = _FakePostgresConnection([True, True])
    monkeypatch.setattr(
        scrape_runtime, "engine", _FakePostgresEngine(connection=connection)
    )

    assert scrape_runtime.acquire_scrape_slot() is True
    assert connection.statements[0].startswith("SELECT pg_try_advisory_lock")
    scrape_runtime.release_scrape_slot()

    assert connection.statements[1].startswith("SELECT pg_advisory_unlock")
    assert connection.committed == 2
    assert connection.closed is True


def test_postgres_advisory_lock_conflict_releases_local_mutex(monkeypatch):
    connection = _FakePostgresConnection([False])
    monkeypatch.setattr(
        scrape_runtime, "engine", _FakePostgresEngine(connection=connection)
    )

    assert scrape_runtime.acquire_scrape_slot() is False
    assert connection.closed is True

    # A later caller can retry after the remote lock becomes available.
    next_connection = _FakePostgresConnection([True, True])
    monkeypatch.setattr(
        scrape_runtime, "engine", _FakePostgresEngine(connection=next_connection)
    )
    assert scrape_runtime.acquire_scrape_slot() is True
    scrape_runtime.release_scrape_slot()


def test_postgres_advisory_lock_connection_error_releases_local_mutex(monkeypatch):
    monkeypatch.setattr(
        scrape_runtime,
        "engine",
        _FakePostgresEngine(error=OSError("database unavailable")),
    )

    try:
        scrape_runtime.acquire_scrape_slot()
    except OSError as exc:
        assert str(exc) == "database unavailable"
    else:
        raise AssertionError("database lock acquisition error was suppressed")

    assert scrape_runtime._SCRAPE_LOCK.acquire(blocking=False) is True
    scrape_runtime._SCRAPE_LOCK.release()


def test_scrape_cycle_skips_unreachable_institutions_during_extraction_backfill(monkeypatch):
    seen_skips = []
    session = _FakeSession()
    stop = Event()
    monkeypatch.setattr(scrape_runtime, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        scrape_runtime,
        "fetch_all",
        lambda _db, **_kwargs: (
            stop.set()
            or {
                "created": 1,
                "modified": 0,
                "skipped": 5,
                "errors": 1,
                "institutions": [
                    {"institution_id": 1, "slug": "vtu", "status": "ok", "error": None},
                    {
                        "institution_id": 2,
                        "slug": "university-of-delhi",
                        "status": "error",
                        "error": "SourceFetchError: request failed: <urlopen error timed out>",
                    },
                ],
            }
        ),
    )

    def fake_refresh(_db, *, per_institution, skip_institution_ids=None):
        seen_skips.append((per_institution, skip_institution_ids))
        return {"stored": 0, "errors": []}

    monkeypatch.setattr(
        scrape_runtime, "refresh_unknown_document_extractions", fake_refresh
    )
    scrape_runtime.scheduled_scrape_loop(stop, 3_600, logging.getLogger("test-skip"))

    assert seen_skips == [(2, {2})]


def test_remote_sync_endpoints_require_auth_and_update_schedule_freshness(
    client, db_session, monkeypatch
):
    from datetime import datetime, timezone
    from finalsay.config import get_settings
    from finalsay.models import Institution, Notice, ScrapeRun, ScrapeScheduleState

    monkeypatch.setattr(get_settings(), "cron_secret", "sync-secret-123")
    monkeypatch.setattr(get_settings(), "scrape_interval_seconds", 3600)

    student_token = client.post(
        "/api/auth/login",
        data={"username": "student@finalsay.local", "password": "Student123!"},
    ).json()["access_token"]
    student_headers = {"Authorization": f"Bearer {student_token}"}
    admin_token = client.post(
        "/api/auth/login",
        data={"username": "admin@finalsay.local", "password": "AdminPass12345678!"},
    ).json()["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    inst_ok = Institution(
        name="Thapar Live",
        slug="thapar-sync-test",
        source_url="https://www.thapar.edu/students/pages/student-notices",
        scrape_type="thapar_html",
        scrape_enabled=True,
        active=True,
    )
    inst_du = Institution(
        name="DU Sync Test",
        slug="du-sync-test",
        source_url="https://exam.du.ac.in/exam/index.php/notifications",
        scrape_type="du_examination",
        scrape_enabled=True,
        active=True,
    )
    db_session.add_all([inst_ok, inst_du])
    db_session.flush()

    now = datetime.now(timezone.utc)
    db_session.add_all([
        ScrapeRun(
            institution_id=inst_ok.id,
            status="ok",
            found=1,
            created=1,
            modified=0,
            unchanged=0,
            started_at=now,
            completed_at=now,
        ),
        ScrapeRun(
            institution_id=inst_du.id,
            status="error",
            found=0,
            created=0,
            modified=0,
            unchanged=0,
            error="SourceFetchError: request failed: <urlopen error timed out>",
            started_at=now,
            completed_at=now,
        ),
    ])
    state = ScrapeScheduleState(
        id=1,
        status="partial",
        last_attempted_at=now,
        last_completed_at=now,
        last_success_at=None,
        last_error="DU Sync Test: timed out",
        failure_streak=1,
    )
    db_session.merge(state)
    db_session.commit()

    # Unauthenticated and student callers must be denied
    assert client.get("/api/ingest/sync/targets").status_code == 403
    assert client.get("/api/ingest/sync/targets", headers=student_headers).status_code == 403
    assert client.post("/api/ingest/sync", json={"institution_slug": "du-sync-test"}, headers=student_headers).status_code == 403

    targets = client.get(
        "/api/ingest/sync/targets?slugs=du-sync-test",
        headers={"X-Cron-Secret": "sync-secret-123"},
    )
    assert targets.status_code == 200
    assert [t["slug"] for t in targets.json()] == ["du-sync-test"]

    sync_res = client.post(
        "/api/ingest/sync",
        headers={"X-Cron-Secret": "sync-secret-123"},
        json={
            "institution_slug": "du-sync-test",
            "found": 1,
            "status": "ok",
            "supports_backfill": True,
            "backfill_cursor": "https://exam.du.ac.in/exam/index.php/notifications?offset=20",
            "backfill_complete": False,
            "snapshot_complete": False,
            "snapshot_keys": ["https://exam.du.ac.in/exam/uploads/new.pdf"],
            "notices": [
                {
                    "text": "Issued by: University of Delhi\nSubject: Revised Date Sheet Dec 2026\nExams begin on 18 December 2026.",
                    "source_url": "https://exam.du.ac.in/exam/uploads/new.pdf",
                    "external_id": "https://exam.du.ac.in/exam/uploads/new.pdf",
                    "metadata": {
                        "title": "Revised Date Sheet Dec 2026",
                        "source_date": "16 December 2026",
                        "attachment_url": "https://exam.du.ac.in/exam/uploads/new.pdf",
                        "extraction_quality": "extracted",
                        "source_etag": '"etag-du-1"',
                    },
                }
            ],
        },
    )
    assert sync_res.status_code == 200
    payload = sync_res.json()
    assert payload["created"] == 1
    assert payload["schedule_status"] == "ok"
    assert payload["failed_sources"] == []
    assert payload["last_success_at"] is not None

    saved = db_session.query(Notice).filter(Notice.institution_id == inst_du.id, Notice.kind == "official").one()
    assert saved.title == "Revised Date Sheet Dec 2026"
    assert saved.source_etag == '"etag-du-1"'

    sched = client.get("/api/ingest/schedule", headers=admin_headers)
    assert sched.status_code == 200
    assert sched.json()["status"] == "ok"
    assert sched.json()["last_error"] is None
    assert sched.json()["last_success_at"] is not None


def test_remote_sync_cli_collects_and_pushes_batches(monkeypatch):
    from finalsay.adapters.base import RawNotice
    from finalsay.services import remote_sync

    posts = []

    def fake_http_json(url, *, method="GET", payload=None, cron_secret=None, **_kwargs):
        assert cron_secret == "sync-secret"
        if method == "GET":
            assert url.endswith("/ingest/sync/targets?slugs=university-of-delhi")
            return [
                {
                    "slug": "university-of-delhi",
                    "name": "University of Delhi Examination",
                    "source_url": "https://exam.du.ac.in/exam/index.php/notifications",
                    "scrape_type": "du_examination",
                    "backfill_cursor": None,
                    "backfill_complete": False,
                    "snapshot_cursor": None,
                    "document_validators": {},
                }
            ]
        posts.append((url, payload))
        return {
            "status": "ok",
            "institution_slug": payload["institution_slug"],
            "found": payload["found"],
            "created": len(payload["notices"]),
            "modified": 0,
            "skipped": 0,
            "removed": 0,
            "schedule_status": "ok",
            "failed_sources": [],
            "last_success_at": "2026-12-16T20:00:00Z",
        }

    class FakeAdapter:
        supports_backfill = True
        source_listing_count = 1
        not_modified_count = 0
        source_snapshot_complete = False
        source_snapshot_keys = {"du:1"}
        source_snapshot_cursor = None
        backfill_next_cursor = "offset:20"
        backfill_complete = False
        errors: list[str] = []

        def fetch(self):
            return [
                RawNotice(
                    text="Issued by: University of Delhi\nSubject: Exam Schedule Dec 2026",
                    source_url="https://exam.du.ac.in/exam/uploads/schedule.pdf",
                    institution_slug="university-of-delhi",
                    external_id="https://exam.du.ac.in/exam/uploads/schedule.pdf",
                    metadata={"title": "Exam Schedule Dec 2026", "extraction_quality": "extracted"},
                )
            ]

    monkeypatch.setattr(remote_sync, "_http_json", fake_http_json)
    monkeypatch.setattr(remote_sync, "create_live_adapter", lambda _spec: FakeAdapter())

    summary = remote_sync.run_remote_sync(
        api_url="https://example.azurecontainerapps.io/api",
        slugs=["university-of-delhi"],
        cron_secret="sync-secret",
    )
    assert summary["synced"] == 1
    assert summary["had_errors"] is False
    assert len(posts) == 1
    assert posts[0][0] == "https://example.azurecontainerapps.io/api/ingest/sync"
    assert posts[0][1]["notices"][0]["metadata"]["title"] == "Exam Schedule Dec 2026"
    assert posts[0][1]["backfill_cursor"] == "offset:20"


def test_remote_sync_only_slugs_requires_all_latest_runs_ok(
    db_session, monkeypatch
):
    from datetime import datetime, timezone
    import logging
    from finalsay.config import get_settings
    from finalsay.models import Institution, ScrapeRun
    from finalsay.services import ingestion, scrape_runtime

    monkeypatch.setattr(get_settings(), "remote_sync_only_slugs", "university-of-delhi")
    inst_thapar = Institution(
        name="Thapar",
        slug="thapar-local",
        source_url="https://www.thapar.edu/students/pages/student-notices",
        scrape_type="thapar_html",
        scrape_enabled=True,
        active=True,
    )
    inst_du = Institution(
        name="DU",
        slug="university-of-delhi",
        source_url="https://exam.du.ac.in/exam/index.php/notifications",
        scrape_type="du_examination",
        scrape_enabled=True,
        active=True,
    )
    db_session.add_all([inst_thapar, inst_du])
    db_session.commit()

    def fake_fetch_all(db, *, source_slugs=None, **_kwargs):
        # Verify fetch_all skips remote-only slug when source_slugs is omitted
        assert source_slugs is None
        now = datetime.now(timezone.utc)
        db.add(
            ScrapeRun(
                institution_id=inst_thapar.id,
                status="ok",
                found=1,
                created=1,
                modified=0,
                unchanged=0,
                started_at=now,
                completed_at=now,
            )
        )
        db.commit()
        return {
            "created": 1,
            "modified": 0,
            "skipped": 0,
            "removed": 0,
            "errors": 0,
            "institutions": [{"institution_id": inst_thapar.id, "slug": "thapar-local", "status": "ok", "error": None}],
        }

    monkeypatch.setattr(scrape_runtime, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(scrape_runtime, "_run_document_extraction_refresh", lambda *_a, **_kw: {"stored": 0, "errors": []})
    monkeypatch.setattr(scrape_runtime, "_persist_document_extraction_errors", lambda *_a, **_kw: None)

    # DU has no run yet -> schedule stays partial
    res1 = scrape_runtime.run_scheduled_poll_cycle(3600, logging.getLogger("test"), force=True)
    assert res1["status"] == "partial"
    assert res1["failed_sources"] == ["university-of-delhi"]

    # After DU remote run succeeds -> schedule becomes ok
    now = datetime.now(timezone.utc)
    db_session.add(
        ScrapeRun(
            institution_id=inst_du.id,
            status="ok",
            found=1,
            created=1,
            modified=0,
            unchanged=0,
            started_at=now,
            completed_at=now,
        )
    )
    db_session.commit()
    res2 = scrape_runtime.run_scheduled_poll_cycle(3600, logging.getLogger("test"), force=True)
    assert res2["status"] == "ok"
    assert res2["failed_sources"] == []
    assert res2["last_success_at"] is not None


def test_run_scheduled_poll_cycle_invokes_remote_poller_and_avoids_5min_loop(
    db_session, monkeypatch
):
    from datetime import datetime, timezone
    import logging
    from finalsay.config import get_settings
    from finalsay.models import Institution, ScrapeRun, ScrapeScheduleState
    from finalsay.services import scrape_runtime

    settings = get_settings()
    monkeypatch.setattr(settings, "remote_sync_only_slugs", "university-of-delhi,university-of-mumbai")
    monkeypatch.setattr(settings, "remote_poller_url", "https://india-poller.example.invalid")
    monkeypatch.setattr(settings, "remote_poller_slugs", "university-of-mumbai")
    monkeypatch.setattr(settings, "cron_secret", "test-cron-secret")

    inst_vtu = Institution(
        name="VTU",
        slug="vtu",
        source_url="https://vtu.ac.in/",
        scrape_type="vtu_examination",
        scrape_enabled=True,
        active=True,
    )
    inst_mumbai = Institution(
        name="Mumbai",
        slug="university-of-mumbai",
        source_url="https://mu.ac.in/circular.php",
        scrape_type="mumbai_circulars",
        scrape_enabled=True,
        active=True,
    )
    inst_du = Institution(
        name="DU",
        slug="university-of-delhi",
        source_url="https://exam.du.ac.in/exam/index.php/notifications",
        scrape_type="du_examination",
        scrape_enabled=True,
        active=True,
    )
    db_session.add_all([inst_vtu, inst_mumbai, inst_du])
    db_session.commit()

    def fake_fetch_all(db, *, source_slugs=None, **_kwargs):
        now = datetime.now(timezone.utc)
        db.add(
            ScrapeRun(
                institution_id=inst_vtu.id,
                status="ok",
                found=2,
                created=0,
                modified=0,
                unchanged=2,
                started_at=now,
                completed_at=now,
            )
        )
        db.commit()
        return {
            "created": 0,
            "modified": 0,
            "skipped": 2,
            "removed": 0,
            "errors": 0,
            "institutions": [{"institution_id": inst_vtu.id, "slug": "vtu", "status": "ok", "error": None}],
        }

    called: list[str] = []

    def fake_remote_sync(logger, *, slugs=None, timeout=180.0):
        called.append("polled")
        now = datetime.now(timezone.utc)
        db_session.add(
            ScrapeRun(
                institution_id=inst_mumbai.id,
                status="ok",
                found=5,
                created=5,
                modified=0,
                unchanged=0,
                started_at=now,
                completed_at=now,
            )
        )
        db_session.commit()
        return {
            "status": "ok",
            "had_errors": False,
            "results": [{"institution_slug": "university-of-mumbai", "created": 5, "modified": 0, "skipped": 0}],
        }

    monkeypatch.setattr(scrape_runtime, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(scrape_runtime, "_run_document_extraction_refresh", lambda *_a, **_kw: {"stored": 0, "errors": []})
    monkeypatch.setattr(scrape_runtime, "_persist_document_extraction_errors", lambda *_a, **_kw: None)
    monkeypatch.setattr(scrape_runtime, "trigger_remote_poller_sync", fake_remote_sync)

    res = scrape_runtime.run_scheduled_poll_cycle(3600, logging.getLogger("test"), force=True)
    assert called == ["polled"]
    assert res["created"] == 5
    assert res["skipped"] == 2
    assert res["checked_sources"] == 2
    assert res["status"] == "partial"
    assert res["failed_sources"] == ["university-of-delhi"]

    state = db_session.get(ScrapeScheduleState, 1)
    assert state is not None
    assert state.failure_streak == 0
    assert (state.next_scheduled_at - state.last_completed_at).total_seconds() >= 3590


def test_trigger_remote_poller_sync_handles_errors_cleanly(monkeypatch):
    import logging
    import urllib.request
    from finalsay.config import get_settings
    from finalsay.services import scrape_runtime

    settings = get_settings()
    monkeypatch.setattr(settings, "remote_poller_url", "https://india-poller.example.invalid")
    monkeypatch.setattr(settings, "remote_poller_slugs", "university-of-mumbai")
    monkeypatch.setattr(settings, "cron_secret", "test-cron-secret")

    seen: list[tuple[str, str]] = []

    def fake_urlopen(req, timeout=0):
        seen.append((req.full_url, req.get_header("X-cron-secret") or ""))
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out = scrape_runtime.trigger_remote_poller_sync(logging.getLogger("test"))
    assert seen == [("https://india-poller.example.invalid/sync?slugs=university-of-mumbai", "test-cron-secret")]
    assert out is not None
    assert out["had_errors"] is True
    assert "TimeoutError" in out["error"]
