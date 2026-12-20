"""Shared lock and interval scheduler for configured source polling."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from threading import Event, Lock, Thread, local
from urllib.parse import urlsplit

if sys.platform == "win32":
    import msvcrt

    class fcntl:  # minimal Windows stand-in for the two calls used below
        LOCK_EX = 1
        LOCK_NB = 2
        LOCK_UN = 8

        @staticmethod
        def flock(fd, op):
            os.lseek(fd, 0, 0)
            if op & fcntl.LOCK_UN:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                return
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BlockingIOError from exc
else:
    import fcntl

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from finalsay.db import SessionLocal, engine
from finalsay.models import ApplicationSetting, Institution, ScrapeRun, ScrapeScheduleState
from finalsay.services.document_extraction_backfill import (
    refresh_unknown_document_extractions,
)
from finalsay.services.ingestion import fetch_all

_SCRAPE_LOCK = Lock()
_SCHEDULER_THREAD_LOCK = Lock()
_SCHEDULER_THREAD: Thread | None = None
_DATABASE_LOCK = local()
_POSTGRES_ADVISORY_LOCK_KEY = 0x46494E414C534159  # stable ASCII key: "FINALSAY"
_SOURCE_RETRY_BASE_SECONDS = 300
_SOURCE_RETRY_MAX_SECONDS = 3_600
_TRANSIENT_SOURCE_ERROR_MARKERS = (
    "request failed:",
    "could not resolve configured source host",
    "dns lookup timed out",
    "timed out",
    "timeouterror",
    "connection reset",
    "connection refused",
    "temporary failure",
    "temporarily unavailable",
    "http error 429",
    "http error 500",
    "http error 502",
    "http error 503",
    "http error 504",
    "http 429",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
)


def _source_retry_delay(interval_seconds: int, failure_streak: int) -> int:
    """Return a bounded exponential delay after a failed scheduled cycle."""
    exponent = max(0, failure_streak - 1)
    retry_seconds = min(
        _SOURCE_RETRY_MAX_SECONDS,
        _SOURCE_RETRY_BASE_SECONDS * (2**exponent),
    )
    return min(interval_seconds, retry_seconds)


def _configured_interval_seconds(fallback: int) -> int:
    """Read the admin override without making scheduler availability depend on it."""
    db = SessionLocal()
    try:
        setting = db.get(ApplicationSetting, "scrape_interval_seconds")
        if setting is None:
            return fallback
        value = int(setting.value)
        return value if value > 0 else fallback
    except Exception:  # noqa: BLE001 - retain env/default cadence if the setting store is unavailable
        return fallback
    finally:
        db.close()


def _wait_until_next_poll(
    stop_event: Event,
    interval_seconds: int,
) -> bool:
    """Wait on persisted due time and reload interval changes at least once/minute."""
    while not stop_event.is_set():
        db = SessionLocal()
        try:
            state = db.get(ScrapeScheduleState, 1)
            if state is None:
                state = ScrapeScheduleState(
                    id=1,
                    status="idle",
                    next_scheduled_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
                db.add(state)
                db.commit()
            if state.status == "running" or state.next_scheduled_at is None:
                delay = 0
            else:
                due = state.next_scheduled_at
                if due.tzinfo is not None:
                    due = due.astimezone(timezone.utc).replace(tzinfo=None)
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                delay = max(0, int((due - now).total_seconds()))
        except Exception:  # noqa: BLE001 - retry promptly if durable schedule is unavailable
            db.rollback()
            delay = 0
        finally:
            db.close()
        if delay <= 0:
            return False
        if stop_event.wait(min(delay, 60)):
            return True
    return True


def _has_transient_source_errors(summary: dict, extraction_summary: dict) -> bool:
    """Only accelerate retries for failures likely to clear without operator action.

    Expected partial results such as an in-progress historical backfill,
    allowlist-skipped attachments, or a consistently oversized PDF remain on
    the normal cadence. Network and upstream service failures retry sooner.
    """
    errors = [
        str(result.get("error") or "")
        for result in summary.get("institutions", [])
    ]
    errors.extend(str(error) for error in extraction_summary.get("errors", []))
    if summary.get("errors") and not errors:
        # An aggregate error without source details is safer to retry.
        return True
    return any(
        marker in error.casefold()
        for error in errors
        for marker in _TRANSIENT_SOURCE_ERROR_MARKERS
    )


def _failed_institution_ids_for_extraction_skip(summary: dict) -> set[int]:
    """Return institution IDs whose fetch_all run failed with a transport outage."""
    failed: set[int] = set()
    for item in summary.get("institutions", []):
        if item.get("status") != "error":
            continue
        inst_id = item.get("institution_id")
        if not isinstance(inst_id, int):
            continue
        err = str(item.get("error") or "").casefold()
        if any(marker in err for marker in _TRANSIENT_SOURCE_ERROR_MARKERS):
            failed.add(inst_id)
    return failed


def _run_document_extraction_refresh(db: Session, summary: dict) -> dict:
    failed_ids = _failed_institution_ids_for_extraction_skip(summary)
    if failed_ids:
        return refresh_unknown_document_extractions(
            db, per_institution=2, skip_institution_ids=failed_ids
        )
    return refresh_unknown_document_extractions(db, per_institution=2)


def _persist_document_extraction_errors(
    db: Session, extraction_summary: dict, logger: logging.Logger
) -> None:
    for institution_result in extraction_summary.get("institutions", []):
        institution_errors = institution_result.get("errors", [])
        if not institution_errors:
            continue
        for error in institution_errors:
            logger.warning(
                "Scheduled document extraction failed for %s: %s",
                institution_result["slug"],
                error,
            )
        latest_run = db.scalar(
            select(ScrapeRun)
            .where(ScrapeRun.institution_id == institution_result["institution_id"])
            .order_by(ScrapeRun.id.desc())
            .limit(1)
        )
        if latest_run is None:
            continue
        detail = "; ".join(institution_errors)[:1500]
        prefix = f"document extraction errors: {detail}"
        latest_run.error = (
            f"{latest_run.error} | {prefix}" if latest_run.error else prefix
        )[:4000]
        if latest_run.status == "ok":
            latest_run.status = "partial"


def acquire_scrape_slot() -> bool:
    """Claim the poll slot locally and, on PostgreSQL, across API processes.

    PostgreSQL holds a session-level advisory lock on a dedicated pooled
    connection for the duration of a poll. SQLite uses a host-local file lock
    so an API worker and a separate CLI/manual poll cannot overlap.
    """
    if not _SCRAPE_LOCK.acquire(blocking=False):
        return False

    connection = None
    try:
        if engine.dialect.name == "postgresql":
            connection = engine.connect()
            acquired = connection.execute(
                text("SELECT pg_try_advisory_lock(:lock_key)"),
                {"lock_key": _POSTGRES_ADVISORY_LOCK_KEY},
            ).scalar_one()
            connection.commit()
            if not acquired:
                connection.close()
                _SCRAPE_LOCK.release()
                return False
            _DATABASE_LOCK.connection = connection
        elif engine.dialect.name == "sqlite":
            database_path = engine.url.database
            if database_path and database_path != ":memory:":
                absolute_path = os.path.abspath(database_path)
                lock_name = hashlib.sha256(absolute_path.encode()).hexdigest()
                lock_path = os.path.join(
                    tempfile.gettempdir(), f"finalsay-scrape-{lock_name}.lock"
                )
                file_descriptor = os.open(
                    lock_path, os.O_CREAT | os.O_RDWR, 0o600
                )
                try:
                    fcntl.flock(file_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(file_descriptor)
                    _SCRAPE_LOCK.release()
                    return False
                _DATABASE_LOCK.file_descriptor = file_descriptor
        return True
    except Exception:
        try:
            if connection is not None:
                connection.close()
        finally:
            _SCRAPE_LOCK.release()
        raise


def release_scrape_slot() -> None:
    connection = getattr(_DATABASE_LOCK, "connection", None)
    file_descriptor = getattr(_DATABASE_LOCK, "file_descriptor", None)
    try:
        if connection is not None:
            try:
                connection.execute(
                    text("SELECT pg_advisory_unlock(:lock_key)"),
                    {"lock_key": _POSTGRES_ADVISORY_LOCK_KEY},
                ).scalar_one()
                connection.commit()
            finally:
                connection.close()
                del _DATABASE_LOCK.connection
        if file_descriptor is not None:
            try:
                fcntl.flock(file_descriptor, fcntl.LOCK_UN)
            finally:
                os.close(file_descriptor)
                del _DATABASE_LOCK.file_descriptor
    finally:
        _SCRAPE_LOCK.release()


def is_scrape_running() -> bool:
    """Return True if a poll lock is currently held in this or another local process."""
    if not _SCRAPE_LOCK.acquire(blocking=False):
        return True
    try:
        if engine.dialect.name == "postgresql":
            with engine.connect() as connection:
                acquired = connection.execute(
                    text("SELECT pg_try_advisory_lock(:lock_key)"),
                    {"lock_key": _POSTGRES_ADVISORY_LOCK_KEY},
                ).scalar_one()
                if acquired:
                    connection.execute(
                        text("SELECT pg_advisory_unlock(:lock_key)"),
                        {"lock_key": _POSTGRES_ADVISORY_LOCK_KEY},
                    )
                    connection.commit()
                    return False
                connection.commit()
                return True
        if engine.dialect.name == "sqlite":
            database_path = engine.url.database
            if database_path and database_path != ":memory:":
                absolute_path = os.path.abspath(database_path)
                lock_name = hashlib.sha256(absolute_path.encode()).hexdigest()
                lock_path = os.path.join(
                    tempfile.gettempdir(), f"finalsay-scrape-{lock_name}.lock"
                )
                if os.path.exists(lock_path):
                    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
                    try:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            return True
                        try:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                        except OSError:
                            pass
                    finally:
                        os.close(fd)
        return False
    finally:
        _SCRAPE_LOCK.release()


def record_schedule_running(db: Session) -> ScrapeScheduleState:
    """Persist that a source poll has started."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    state = db.get(ScrapeScheduleState, 1)
    if state is None:
        state = ScrapeScheduleState(id=1, status="running", next_scheduled_at=now)
        db.add(state)
    state.status = "running"
    state.last_attempted_at = now
    state.last_error = None
    db.flush()
    return state


def record_schedule_result(
    db: Session,
    summary: dict,
    extraction_refresh: dict | None,
    interval_seconds: int,
    logger: logging.Logger,
) -> ScrapeScheduleState:
    """Update persistent schedule state and error summary after any poll."""
    extraction_summary = extraction_refresh or {"stored": 0, "errors": []}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    state = db.get(ScrapeScheduleState, 1)
    if state is None:
        state = ScrapeScheduleState(id=1, status="idle")
        db.add(state)
        db.flush()

    failure_streak = state.failure_streak or 0
    if interval_seconds > 0 and (summary.get("remote_failed") or _has_transient_source_errors(summary, extraction_summary)):
        failure_streak += 1
        next_delay = _source_retry_delay(interval_seconds, failure_streak)
        logger.warning(
            "Source poll had transient errors; retrying in %d seconds (failure streak %d)",
            next_delay,
            failure_streak,
        )
    else:
        failure_streak = 0
        next_delay = interval_seconds

    has_errors = bool(
        summary.get("errors") or extraction_summary.get("errors")
        or summary.get("failed_sources") or not (summary.get("institutions") or summary.get("remote_count"))
    )
    state.status = "partial" if has_errors else "ok"
    state.last_completed_at = now
    if not has_errors:
        state.last_success_at = now
    state.failure_streak = failure_streak
    state.next_scheduled_at = (
        now + timedelta(seconds=next_delay) if interval_seconds > 0 else None
    )
    errors = [
        f"{item.get('name') or item.get('slug')}: {item['error']}"
        for item in summary.get("institutions", [])
        if item.get("error")
    ]
    errors.extend(str(error) for error in extraction_summary.get("errors", []))
    if summary.get("remote_error"):
        errors.append(summary["remote_error"])
    if summary.get("failed_sources"):
        errors.append("Missing or failed sources: " + ", ".join(summary["failed_sources"]))
    state.last_error = " | ".join(errors)[:4_000] or None
    db.flush()
    return state


def _latest_failed_sources(
    db: Session, interval_seconds: int = 3600,
) -> tuple[list[str], list[str], datetime | None]:
    """Return failed sources, diagnostics and the oldest successful coverage timestamp."""
    enabled_sources = list(
        db.scalars(
            select(Institution)
            .where(
                Institution.active.is_(True),
                Institution.scrape_enabled.is_(True),
                Institution.scrape_type != "fixture",
            )
            .order_by(Institution.id)
        ).all()
    )
    failed_sources: list[str] = []
    errors: list[str] = []
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(seconds=max(interval_seconds, 1) + 1800)
    oldest = None
    for source in enabled_sources:
        latest = db.scalar(
            select(ScrapeRun)
            .where(ScrapeRun.institution_id == source.id)
            .order_by(ScrapeRun.id.desc())
            .limit(1)
        )
        completed = latest.completed_at if latest else None
        if completed and completed.tzinfo:
            completed = completed.astimezone(timezone.utc).replace(tzinfo=None)
        if (not completed or not cutoff <= completed <= now + timedelta(minutes=2)
                or latest.status != "ok" or latest.error):
            failed_sources.append(source.slug)
            if latest is not None and latest.error:
                errors.append(f"{source.name}: {latest.error}")
        else:
            oldest = min(oldest, completed) if oldest else completed
    return failed_sources, errors, oldest


def recompute_schedule_state_from_latest_runs(
    db: Session,
    interval_seconds: int,
) -> dict[str, object]:
    """Recompute ScrapeScheduleState after an external/partial institution sync."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    state = db.get(ScrapeScheduleState, 1)
    if state is None:
        state = ScrapeScheduleState(id=1, status="idle")
        db.add(state)
        db.flush()

    failed_sources, errors, oldest = _latest_failed_sources(db, interval_seconds)
    # A callback during a poll cannot certify the entire cycle.
    if state.status == "running":
        return {"status": state.status, "failed_sources": failed_sources, "last_success_at": state.last_success_at}

    state.last_completed_at = now
    if oldest and not failed_sources:
        state.status = "ok"
        state.last_success_at = oldest
        state.failure_streak = 0
        state.last_error = None
        # Independent uploads must not postpone the next local cycle.
    else:
        state.status = "partial"
        state.last_error = " | ".join(errors)[:4_000] or state.last_error
    db.flush()
    return {
        "status": state.status,
        "failed_sources": failed_sources,
        "last_success_at": state.last_success_at,
    }


def start_background_scrape(interval_seconds: int, logger: logging.Logger) -> bool:
    """Start an immediate one-off poll on a background thread; return False if busy."""
    startup_done = Event()
    outcome: dict[str, bool] = {"acquired": False}

    def _worker() -> None:
        acquired = False
        try:
            acquired = acquire_scrape_slot()
            outcome["acquired"] = acquired
        except Exception:  # noqa: BLE001
            outcome["acquired"] = False
            logger.exception("Could not acquire scrape lock for manual background poll")
        finally:
            startup_done.set()
        if not acquired:
            return

        db = SessionLocal()
        try:
            record_schedule_running(db)
            db.commit()
            summary = fetch_all(db, include_fixtures=False, commit_each_source=True)
            extraction_refresh = _run_document_extraction_refresh(db, summary)
            _persist_document_extraction_errors(db, extraction_refresh, logger)
            configured = _configured_interval_seconds(interval_seconds)
            finish_poll(db, summary, extraction_refresh, configured, logger)
            db.commit()
            logger.info(
                "Manual background poll completed: created=%d modified=%d unchanged=%d errors=%d",
                summary["created"],
                summary["modified"],
                summary["skipped"],
                summary["errors"],
            )
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.exception("Manual background poll failed")
            try:
                state = db.get(ScrapeScheduleState, 1)
                if state is not None:
                    now = datetime.now(timezone.utc).replace(tzinfo=None)
                    state.status = "error"
                    state.last_completed_at = now
                    state.last_error = f"Source poll failed: {type(exc).__name__}: {str(exc)[:300]}"
                    db.commit()
            except Exception:
                db.rollback()
        finally:
            db.close()
            release_scrape_slot()

    Thread(target=_worker, name="finalsay-manual-poll", daemon=True).start()
    startup_done.wait(timeout=5.0)
    return outcome["acquired"]


def ensure_scheduler_started(
    stop_event: Event, interval_seconds: int, logger: logging.Logger
) -> Thread | None:
    """Start the background scheduled poller once when interval > 0."""
    global _SCHEDULER_THREAD
    if interval_seconds <= 0:
        return None
    with _SCHEDULER_THREAD_LOCK:
        if _SCHEDULER_THREAD is not None and _SCHEDULER_THREAD.is_alive():
            return _SCHEDULER_THREAD
        worker = Thread(
            target=scheduled_scrape_loop,
            args=(stop_event, interval_seconds, logger),
            name="finalsay-notice-scraper",
            daemon=True,
        )
        worker.start()
        _SCHEDULER_THREAD = worker
        logger.info("Scheduled notice polling enabled (every %d seconds)", interval_seconds)
        return worker


def trigger_remote_poller_sync(
    logger: logging.Logger,
    *,
    slugs: list[str] | None = None,
    timeout: float = 180.0,
) -> dict | None:
    """Invoke a configured region-reachable poller endpoint (e.g. Azure centralindia)."""
    from finalsay.config import get_settings

    settings = get_settings()
    base_url = (settings.remote_poller_url or "").strip().rstrip("/")
    cron_secret = (settings.cron_secret or "").strip()
    if not base_url or not cron_secret:
        return None
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        logger.warning("Ignoring invalid remote_poller_url %r", base_url)
        return None

    target_slugs = slugs or [
        s.strip()
        for s in (settings.remote_poller_slugs or "").split(",")
        if s.strip()
    ]
    query = f"?slugs={','.join(target_slugs)}" if target_slugs else ""
    req = urllib.request.Request(
        f"{base_url}/sync{query}",
        data=b"",
        headers={"X-Cron-Secret": cron_secret, "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                return {"had_errors": True, "error": "Invalid poller response"}
            return payload
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        logger.warning("Remote poller sync returned HTTP %s: %s", exc.code, body)
        return {
            "status": "error",
            "had_errors": True,
            "error": f"HTTP {exc.code}: {body}",
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Remote poller sync failed cleanly: %s: %s",
            type(exc).__name__,
            str(exc)[:200],
        )
        return {
            "status": "error",
            "had_errors": True,
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
        }


def finish_poll(
    db: Session, summary: dict, extraction: dict | None,
    interval_seconds: int, logger: logging.Logger,
) -> ScrapeScheduleState:
    """Combine local and regional results before changing success or retry state."""
    from finalsay.config import get_settings

    settings = get_settings()
    configured = bool(settings.remote_poller_url and settings.cron_secret)
    failed = {item["slug"] for item in summary.get("institutions", [])
              if item.get("error") and item.get("slug")}
    for item in (extraction or {}).get("institutions", []):
        if item.get("errors") and item.get("slug"):
            failed.add(item["slug"])
    if configured:
        db.commit()
        remote = trigger_remote_poller_sync(logger) or {}
        items = [row for row in remote.get("results") or [] if isinstance(row, dict)]
        expected = {slug.strip() for slug in (settings.remote_poller_slugs or "").split(",") if slug.strip()}
        received = {row.get("institution_slug") for row in items if row.get("institution_slug")}
        missing = expected - received
        failed.update(missing)
        summary["remote_count"] = len(received)
        for row in items:
            for field in ("created", "modified", "skipped"):
                summary[field] += int(row.get(field) or 0)
        if (remote.get("had_errors") or remote.get("status") != "ok" or missing
                or not received or len(received) != len(items)
                or any(row.get("status", "ok") != "ok" for row in items)):
            summary["remote_failed"] = True
            summary["remote_error"] = str(remote.get("error") or "Remote poll failed")
            summary["errors"] += 1
            failed.update(expected or {"remote-poller"})
    if configured or settings.remote_sync_only_slugs:
        unavailable, _, _ = _latest_failed_sources(db, interval_seconds)
        failed.update(unavailable)
    summary["failed_sources"] = sorted(failed)
    return record_schedule_result(db, summary, extraction, interval_seconds, logger)


def run_scheduled_poll_cycle(
    interval_seconds: int,
    logger: logging.Logger,
    *,
    force: bool = False,
) -> dict:
    """Execute one locked scheduled poll cycle; used by both the worker loop and /cron."""
    if not acquire_scrape_slot():
        logger.info("Skipping scheduled notice poll because another poll is active")
        db_ro = SessionLocal()
        try:
            st = db_ro.get(ScrapeScheduleState, 1)
            return {
                "status": "busy",
                "last_success_at": st.last_success_at.isoformat() if st and st.last_success_at else None,
                "last_attempted_at": st.last_attempted_at.isoformat() if st and st.last_attempted_at else None,
                "last_completed_at": st.last_completed_at.isoformat() if st and st.last_completed_at else None,
            }
        except Exception:  # noqa: BLE001
            return {"status": "busy"}
        finally:
            db_ro.close()

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        state = db.get(ScrapeScheduleState, 1)
        if state is None:
            state = ScrapeScheduleState(id=1, status="idle", next_scheduled_at=now)
            db.add(state)
            db.flush()
        if not force and state.status != "running" and state.next_scheduled_at is not None:
            due = state.next_scheduled_at
            if due.tzinfo is not None:
                due = due.astimezone(timezone.utc).replace(tzinfo=None)
            if due > now:
                failed_sources, _, oldest = _latest_failed_sources(db, interval_seconds)
                db.rollback()
                return {
                    "status": "not_due",
                    "has_successful_coverage": oldest is not None,
                    "next_scheduled_at": state.next_scheduled_at,
                    "failed_sources": failed_sources,
                    "last_success_at": state.last_success_at.isoformat() if state.last_success_at else None,
                    "last_attempted_at": state.last_attempted_at.isoformat() if state.last_attempted_at else None,
                    "last_completed_at": state.last_completed_at.isoformat() if state.last_completed_at else None,
                }
        state.status = "running"
        state.last_attempted_at = now
        state.last_error = None
        db.commit()

        summary = fetch_all(db, include_fixtures=False, commit_each_source=True)
        extraction_refresh = _run_document_extraction_refresh(db, summary)
        _persist_document_extraction_errors(db, extraction_refresh, logger)
        interval_seconds = _configured_interval_seconds(interval_seconds)
        state = finish_poll(db, summary, extraction_refresh, interval_seconds, logger)
        db.commit()
        logger.info(
            "Scheduled notice poll completed: created=%d modified=%d unchanged=%d errors=%d extractions=%d extraction_errors=%d",
            summary["created"], summary["modified"], summary["skipped"], summary["errors"],
            extraction_refresh["stored"], len(extraction_refresh["errors"]),
        )
        return {
            "status": state.status,
            "created": summary["created"],
            "modified": summary["modified"],
            "skipped": summary["skipped"],
            "errors": summary["errors"] + len(extraction_refresh.get("errors", [])),
            "checked_sources": len(summary.get("institutions") or ()) + summary.get("remote_count", 0),
            "failed_sources": summary["failed_sources"],
            "last_completed_at": state.last_completed_at.isoformat(),
            "last_success_at": state.last_success_at.isoformat() if state.last_success_at else None,
            "next_scheduled_at": state.next_scheduled_at,
        }
    except Exception:  # noqa: BLE001 - scheduler must survive a failed cycle
        db.rollback()
        logger.exception("Scheduled notice poll failed")
        try:
            state = db.get(ScrapeScheduleState, 1)
            if state is not None:
                state.failure_streak = (state.failure_streak or 0) + 1
                delay = _source_retry_delay(interval_seconds, state.failure_streak)
                state.status = "error"
                state.last_completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
                state.next_scheduled_at = state.last_completed_at + timedelta(seconds=delay)
                state.last_error = "Scheduled notice poll failed; see backend logs for details."
                db.commit()
        except Exception:
            db.rollback()
        return {"status": "error"}
    finally:
        db.close()
        release_scrape_slot()


def scheduled_scrape_loop(stop_event: Event, interval_seconds: int, logger: logging.Logger) -> None:
    """Run a durable, restart-resumable poll job without overlapping another poll.

    A fresh installation gets an immediately due poll. Normal restarts retain
    the persisted next due time. If a process dies mid-poll, the persisted
    ``running`` state is retried as soon as this worker owns the shared lock.
    """
    while not stop_event.is_set():
        interval_seconds = _configured_interval_seconds(interval_seconds)
        if _wait_until_next_poll(stop_event, interval_seconds):
            break
        try:
            result = run_scheduled_poll_cycle(interval_seconds, logger)
        except Exception:  # noqa: BLE001 - retry coordination outages next cycle
            logger.exception("Could not acquire the source-poll coordination lock")
            if stop_event.wait(min(interval_seconds, 60)):
                break
            continue
        if result.get("status") == "busy":
            if stop_event.wait(min(interval_seconds, 60)):
                break
            continue
