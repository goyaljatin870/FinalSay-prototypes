"""Restore pre-scraped notice seed database on startup if database is empty."""

from __future__ import annotations

from datetime import date, datetime, timezone
import gzip
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3

from sqlalchemy import func, select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

DEFAULT_OFFICIAL_CORPUS_PATH = Path(__file__).resolve().parents[1] / "data" / "official_corpus.json.gz"


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def import_official_corpus(
    db: Session,
    *,
    payload: dict | None = None,
    corpus_path: Path | None = None,
) -> dict[str, int]:
    """Import public official notices idempotently without touching users or submissions."""
    from finalsay.models import (
        Institution,
        Notice,
        NoticeDocumentExtraction,
        NoticeField,
        ScrapeProgress,
    )

    if payload is None:
        path = corpus_path or DEFAULT_OFFICIAL_CORPUS_PATH
        if not path.exists():
            return {"inserted": 0, "skipped": 0}
        with gzip.open(path, "rb") as fh:
            payload = json.loads(fh.read().decode("utf-8"))

    inst_by_slug = {
        row.slug: row
        for row in db.scalars(select(Institution).where(Institution.scrape_type != "fixture")).all()
    }
    if not inst_by_slug:
        return {"inserted": 0, "skipped": 0}

    existing_hashes = {
        (inst_id, sha)
        for inst_id, sha in db.execute(
            select(Notice.institution_id, Notice.sha256).where(
                Notice.kind == "official",
                Notice.sha256.is_not(None),
            )
        ).all()
    }
    existing_current_keys = {
        (inst_id, skey)
        for inst_id, skey in db.execute(
            select(Notice.institution_id, Notice.source_key).where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.source_key.is_not(None),
            )
        ).all()
    }

    orig_to_notice: dict[int, Notice] = {}
    pending_prev: list[tuple[Notice, int]] = []
    inserted = 0
    skipped = 0

    for item in payload.get("notices", []):
        slug = item.get("institution_slug")
        inst = inst_by_slug.get(slug)
        if inst is None:
            skipped += 1
            continue
        sha = item.get("sha256")
        source_key = item.get("source_key")
        is_current = bool(item.get("is_current", True))
        if sha and (inst.id, sha) in existing_hashes:
            skipped += 1
            continue
        if is_current and source_key and (inst.id, source_key) in existing_current_keys:
            is_current = False

        notice = Notice(
            institution_id=inst.id,
            kind="official",
            title=item.get("title"),
            issuer=item.get("issuer"),
            published_date=item.get("published_date"),
            published_on=_parse_iso_date(item.get("published_on")),
            notice_date=item.get("notice_date"),
            deadline=item.get("deadline"),
            audience=item.get("audience"),
            action=item.get("action"),
            redacted_text=item.get("redacted_text") or "",
            sha256=sha,
            source_url=item.get("source_url"),
            source_key=source_key,
            source_document_url=item.get("source_document_url"),
            source_etag=item.get("source_etag"),
            source_last_modified=item.get("source_last_modified"),
            source_content_sha256=item.get("source_content_sha256"),
            extraction_quality=item.get("extraction_quality") or "unknown",
            source_state=item.get("source_state") or "active",
            source_last_seen_at=_parse_iso_dt(item.get("source_last_seen_at")),
            source_removed_at=_parse_iso_dt(item.get("source_removed_at")),
            admin_status=item.get("admin_status") or "active",
            version_no=int(item.get("version_no") or 1),
            is_current=is_current,
            created_at=_parse_iso_dt(item.get("created_at")) or datetime.now(timezone.utc).replace(tzinfo=None),
            fields=[
                NoticeField(
                    field_name=f_row["field_name"],
                    value=f_row.get("value"),
                    confidence=float(f_row.get("confidence") or 0.0),
                )
                for f_row in item.get("fields", [])
            ],
            document_extractions=[
                NoticeDocumentExtraction(
                    source_url=ext_row.get("source_url") or "",
                    extracted_text=ext_row.get("extracted_text") or "",
                    extracted_text_sha256=ext_row.get("extracted_text_sha256") or "",
                    extraction_quality=ext_row.get("extraction_quality") or "unknown",
                    extraction_method=ext_row.get("extraction_method") or "unknown",
                    extracted_at=_parse_iso_dt(ext_row.get("extracted_at")) or datetime.now(timezone.utc).replace(tzinfo=None),
                )
                for ext_row in item.get("extractions", [])
            ],
        )
        db.add(notice)

        orig_id = item.get("orig_id")
        if isinstance(orig_id, int):
            orig_to_notice[orig_id] = notice
        prev_orig = item.get("previous_orig_id")
        if isinstance(prev_orig, int):
            pending_prev.append((notice, prev_orig))

        if sha:
            existing_hashes.add((inst.id, sha))
        if is_current and source_key:
            existing_current_keys.add((inst.id, source_key))
        inserted += 1
        if inserted % 500 == 0:
            db.flush()

    db.flush()
    for notice, prev_orig in pending_prev:
        prev_row = orig_to_notice.get(prev_orig)
        if prev_row is not None:
            notice.previous_version_id = prev_row.id

    for prog in payload.get("scrape_progress", []):
        inst = inst_by_slug.get(prog.get("institution_slug"))
        if inst is None:
            continue
        if db.get(ScrapeProgress, inst.id) is None:
            db.add(
                ScrapeProgress(
                    institution_id=inst.id,
                    cursor=prog.get("cursor"),
                    backfill_complete=bool(prog.get("backfill_complete", False)),
                    snapshot_cursor=prog.get("snapshot_cursor"),
                    snapshot_keys_json=prog.get("snapshot_keys_json") or "[]",
                    snapshot_completed_at=_parse_iso_dt(prog.get("snapshot_completed_at")),
                )
            )

    db.commit()
    return {"inserted": inserted, "skipped": skipped}


def seed_official_corpus_if_empty(db: Session, *, corpus_path: Path | None = None) -> dict[str, int]:
    """Load the downloaded official notice corpus when no official notices exist yet."""
    from finalsay.models import Notice

    existing = db.scalar(select(func.count(Notice.id)).where(Notice.kind == "official")) or 0
    if existing > 0:
        return {"inserted": 0, "skipped": 0}
    return import_official_corpus(db, corpus_path=corpus_path)


def _sqlite_target_path() -> str | None:
    db_url = os.environ.get("FINALSAY_DATABASE_URL", "").strip()
    if db_url:
        if not db_url.startswith("sqlite:"):
            return None
        path = db_url.removeprefix("sqlite:///")
        if path == ":memory:" or not path:
            return None
        return path
    return "/app/finalsay.db" if os.path.exists("/app") else "finalsay.db"


def restore_if_needed(*, force: bool = False) -> None:
    target_path = _sqlite_target_path()
    if not target_path:
        return
    seed_candidates = [
        "/app/finalsay_seed.db.gz",
        os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "finalsay_seed.db.gz")
        ),
        "finalsay_seed.db.gz",
    ]
    seed_path = next((p for p in seed_candidates if os.path.exists(p)), None)
    if not seed_path:
        return

    # Never overwrite an existing non-empty live database unless explicitly forced.
    should_restore = force or not os.path.exists(target_path) or os.path.getsize(target_path) == 0

    if should_restore:
        print(f"==> Restoring full notice seed corpus from {seed_path} to {target_path}...")
        tmp_path = f"{target_path}.tmp"
        try:
            parent_dir = os.path.dirname(os.path.abspath(target_path))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            with gzip.open(seed_path, "rb") as f_in, open(tmp_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            os.replace(tmp_path, target_path)
            for sidecar in (f"{target_path}-wal", f"{target_path}-shm"):
                if os.path.exists(sidecar):
                    os.remove(sidecar)
            print(f"==> Restored {target_path} successfully ({os.path.getsize(target_path)} bytes).")
        except Exception as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            print(f"==> Warning: Could not restore seed database: {exc}")

    # Ensure Thapar source records are consolidated and active
    try:
        if os.path.exists(target_path):
            conn = sqlite3.connect(target_path)
            cur = conn.cursor()
            cur.execute("UPDATE user SET institution_id = 4 WHERE institution_id = 10")
            cur.execute("UPDATE notice SET institution_id = 4 WHERE institution_id = 10")
            cur.execute("UPDATE scrape_run SET institution_id = 4 WHERE institution_id = 10")
            cur.execute("UPDATE institution SET active = 0, scrape_enabled = 0 WHERE id = 10")
            cur.execute("UPDATE institution SET active = 1, scrape_enabled = 1 WHERE id = 4")
            if should_restore:
                cur.execute(
                    "UPDATE scrape_schedule_state SET status = 'idle', failure_streak = 0, last_error = NULL "
                    "WHERE id = 1"
                )
            conn.commit()
            conn.close()
    except Exception:
        pass


if __name__ == "__main__":
    restore_if_needed()
