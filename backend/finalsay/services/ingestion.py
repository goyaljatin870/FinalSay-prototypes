"""Ingestion service (module 1, design.md section 4).

Shared helpers used by the ingestion, issuer and seed code paths:

- ``upsert_official`` runs a raw notice through extraction (which redacts and
  extracts fields) and versions it by its stable source key. When a source has
  no key, an identical current content hash remains an idempotency fallback.
- ``create_submission`` runs the same extraction pipeline for a student
  submission and stores the resulting ``submission`` notice.

Only redacted text and extracted fields are ever persisted (GC-5, R2.4).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from finalsay.adapters.base import RawNotice
from finalsay.models import Institution, Notice, NoticeField, ScrapeProgress, ScrapeRun
from finalsay.services import extraction
from finalsay.services import alerts
from finalsay.services.extraction import ExtractionResult
from finalsay.services.notice_dates import parse_publication_date
from finalsay.services.provenance import sha256_notice

_TITLE_LINE_RE = re.compile(
    r"^\s*['\"`‘’“”*•>\-]*\s*(?:subject|title)\s*[:\-]\s*(.*?)\s*$",
    re.IGNORECASE,
)
_NOTICE_HEADING_RE = re.compile(
    r"^\s*(?:notice|circular|notification|corrigendum|addendum)\s*[–—:\-]\s*(.+?)\s*$",
    re.IGNORECASE,
)
# Results notices from the DU examination portal commonly have no "Subject:"
# line. Their OCR begins with a standalone uppercase course heading followed by
# "EXAMINATION, YYYY"; retaining that heading is essential for matching the
# exact official portal listing.
_COURSE_EXAM_HEADING_RE = re.compile(
    r"^\s*((?:certificate|diploma)\s+course\s+in\s+.+?)\s+"
    r"examinations?(?:\s*[,;:]?\s*(?:20\d{2})?)?\s*$",
    re.IGNORECASE,
)
_TITLE_CONTINUATION_STOP_RE = re.compile(
    r"^(?:official listing\s*:|issued by\b|from\s*:|ref(?:erence)?\s*[.,]?\s*no\b|"
    r"the\b|"
    r"notification\s*$|in continuation\b|it is hereby\b|the other contents\b|"
    r"dated\s+\d|date\s*:)",
    re.IGNORECASE,
)
_DEGRADED_QUALITIES = {"listing_only", "unextractable"}
_QUALITY_RANK = {
    "listing_only": 0,
    "unextractable": 1,
    "unknown": 1,
    "extracted": 2,
    "issuer_submitted": 2,
    "student_submitted": 2,
}


def _extract_title(text: str | None) -> str | None:
    """Extract a subject/title heading, including OCR punctuation and wraps."""
    if not text:
        return None
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = _TITLE_LINE_RE.match(line)
        if not match:
            continue
        parts = [match.group(1).strip().strip("\"'`‘’“”.,;:")]
        for continuation in lines[index + 1 : index + 3]:
            if not continuation.strip():
                break
            clean = continuation.strip().lstrip("'\"`‘’“”*•>-").strip()
            if not clean or _TITLE_CONTINUATION_STOP_RE.match(clean):
                break
            parts.append(clean.strip().strip("\"'`‘’“”.,;:"))
        title = " ".join(part for part in parts if part)
        return title[:500] or None
    for line in lines:
        match = _COURSE_EXAM_HEADING_RE.match(line.strip())
        if match:
            title = re.sub(r"\s+", " ", match.group(1)).strip(" \t.,;:-")
            return title[:500] or None
    for line in lines:
        match = _NOTICE_HEADING_RE.match(line.strip())
        if match:
            title = re.sub(r"\s+", " ", match.group(1)).strip(" \t.,;:-")
            return title[:500] or None
    return None


def _set_publication_date(notice: Notice, value: object) -> None:
    """Preserve the source display date and its conservative normalized form."""
    if value is None:
        return
    raw = extraction.normalize_unicode_text(str(value))[:80]
    notice.published_date = raw
    notice.published_on = parse_publication_date(raw)


def _stored_quality(notice: Notice, incoming_text: str) -> str:
    """Infer older rows' quality until their next successful document fetch."""
    quality = notice.extraction_quality or "unknown"
    if quality != "unknown":
        return quality
    current_text = notice.redacted_text or ""
    if "Official listing:" in current_text or (
        "Circular code:" in current_text and len(current_text) < 600
    ):
        return "listing_only"
    # Before extraction_quality existed, successful OCR/PDF records have no
    # structured marker. A clearly longer body remains the safer current copy
    # when the new poll has only a short fallback payload.
    if len(current_text) >= max(500, len(incoming_text) + 100):
        return "extracted"
    return "unknown"


def _preserve_better_current(
    current: Notice, incoming_quality: str, incoming_text: str
) -> bool:
    """Prevent a failed extraction fallback from replacing richer current text."""
    if incoming_quality not in _DEGRADED_QUALITIES:
        return False
    current_quality = _stored_quality(current, incoming_text)
    current_rank = _QUALITY_RANK.get(current_quality, 1)
    incoming_rank = _QUALITY_RANK.get(incoming_quality, 1)
    if current_rank > incoming_rank:
        return True
    return (
        current_rank == incoming_rank
        and current_rank <= 1
        and len(current.redacted_text or "") > len(incoming_text)
    )


def _store_fields(db: Session, notice: Notice, result: ExtractionResult) -> None:
    """Replace a notice's stored fields with the freshly extracted ones."""
    for stale in list(notice.fields):
        db.delete(stale)
    for name, (value, confidence) in result.fields.items():
        db.add(
            NoticeField(
                notice_id=notice.id,
                field_name=name,
                value=value,
                confidence=confidence,
            )
        )


def _clip(value: str | None, limit: int) -> str | None:
    return value[:limit] if value else value


def _result_digest(result: ExtractionResult) -> str:
    """Compute canonical content digest matching persisted clipped columns."""
    return sha256_notice(
        result.redacted_text,
        _clip(result.field_value("issuer"), 200),
        _clip(result.field_value("date"), 80),
        _clip(result.field_value("deadline"), 80),
        _clip(result.field_value("audience"), 200),
        result.field_value("action"),
    )


def _apply_extraction(notice: Notice, result: ExtractionResult) -> None:
    """Copy extracted fields onto the notice columns and compute its hash."""
    notice.redacted_text = result.redacted_text
    notice.issuer = _clip(result.field_value("issuer"), 200)
    notice.notice_date = _clip(result.field_value("date"), 80)
    notice.deadline = _clip(result.field_value("deadline"), 80)
    notice.audience = _clip(result.field_value("audience"), 200)
    notice.action = result.field_value("action")
    notice.sha256 = sha256_notice(
        notice.redacted_text,
        notice.issuer,
        notice.notice_date,
        notice.deadline,
        notice.audience,
        notice.action,
    )


def get_or_create_institution(
    db: Session,
    slug: str,
    name: str,
    source_url: str | None = None,
    scrape_type: str | None = None,
) -> Institution:
    """Return the institution with ``slug``, creating it if absent (idempotent)."""
    institution = db.scalar(select(Institution).where(Institution.slug == slug))
    if institution is None:
        institution = Institution(
            slug=slug,
            name=name,
            source_url=source_url,
            scrape_type=scrape_type or "unconfigured",
        )
        db.add(institution)
        db.flush()
    return institution


def upsert_official(
    db: Session, raw: RawNotice, institution: Institution
) -> tuple[Notice, str]:
    """Upsert an official notice by stable source key, with versioned content.

    Returns ``(notice, outcome)`` where outcome is ``created``, ``modified`` or
    ``unchanged``. Changed source documents are appended as a new Notice row so
    old hashes and Merkle proofs remain verifiable.
    """
    result = extraction.extract(text=raw.text)
    digest = _result_digest(result)
    source_url = (
        extraction.normalize_unicode_text(raw.source_url)[:1_000] if raw.source_url else None
    )
    source_key_value = raw.external_id or source_url
    source_key = (
        extraction.normalize_unicode_text(source_key_value)[:500]
        if source_key_value else None
    )
    incoming_quality = str(raw.metadata.get("extraction_quality", "unknown"))
    incoming_source_hash = raw.metadata.get("source_content_sha256")
    if incoming_source_hash:
        incoming_source_hash = str(incoming_source_hash).strip().lower()
        if not re.fullmatch(r"[a-f0-9]{64}", incoming_source_hash):
            incoming_source_hash = None
    incoming_title = raw.metadata.get("title") or _extract_title(raw.text)
    if incoming_title:
        incoming_title = extraction.normalize_unicode_text(str(incoming_title))[:500]

    def normalized_title(value: str | None) -> str:
        return re.sub(r"[^\w]+", "", (value or "").casefold())

    current = None
    if source_key:
        current = db.scalar(
            select(Notice).where(
                Notice.kind == "official",
                Notice.institution_id == institution.id,
                Notice.source_key == source_key,
                Notice.is_current.is_(True),
            ).order_by(Notice.version_no.desc())
        )
    if current is not None:
        current.source_state = "active"
        current.source_last_seen_at = datetime.now(timezone.utc)
        current.source_removed_at = None
    if current is not None:
        current_source_hash = current.source_content_sha256
        same_source_file = bool(
            incoming_source_hash
            and current_source_hash
            and incoming_source_hash == current_source_hash
        )
        changed_source_file = bool(
            incoming_source_hash
            and current_source_hash
            and incoming_source_hash != current_source_hash
        )
        if same_source_file:
            # The downloaded bytes are authoritative for same-URL file changes.
            # OCR/PDF text can vary across extraction versions even when the
            # official file did not change; do not create a false notice version.
            current.retrieved_at = datetime.now(timezone.utc)
            published_date = raw.metadata.get("source_date")
            if published_date:
                _set_publication_date(current, published_date)
            return current, "unchanged"
        if (
            current.sha256 == digest
            and not changed_source_file
            and normalized_title(current.title) == normalized_title(incoming_title)
        ):
            # Existing rows predate the raw-file fingerprint. Establish a
            # baseline without manufacturing a version on the first poll.
            if incoming_source_hash and not current_source_hash:
                current.source_content_sha256 = incoming_source_hash
            current.retrieved_at = datetime.now(timezone.utc)
            if _QUALITY_RANK.get(incoming_quality, 1) > _QUALITY_RANK.get(
                current.extraction_quality or "unknown", 1
            ):
                current.extraction_quality = incoming_quality
            published_date = raw.metadata.get("source_date")
            if published_date:
                _set_publication_date(current, published_date)
            return current, "unchanged"
    if current is not None and _preserve_better_current(
        current, incoming_quality, result.redacted_text
    ):
        if current.extraction_quality == "unknown":
            current.extraction_quality = _stored_quality(current, result.redacted_text)
        current.retrieved_at = datetime.now(timezone.utc)
        return current, "unchanged"
    # A distinct official source key is a distinct published notice even if
    # its body happens to match another notice. Collapsing by hash here loses
    # source provenance and can make catalog rows disappear from retrieval.
    # Content-hash dedupe remains useful only for sources without stable keys.
    if current is None and not source_key:
        existing = db.scalar(
            select(Notice).where(
                Notice.kind == "official",
                Notice.institution_id == institution.id,
                Notice.sha256 == digest,
                Notice.is_current.is_(True),
            )
        )
        if existing is not None:
            existing.retrieved_at = datetime.now(timezone.utc)
            existing.source_state = "active"
            existing.source_last_seen_at = datetime.now(timezone.utc)
            existing.source_removed_at = None
            if _QUALITY_RANK.get(incoming_quality, 1) > _QUALITY_RANK.get(
                existing.extraction_quality or "unknown", 1
            ):
                existing.extraction_quality = incoming_quality
            published_date = raw.metadata.get("source_date")
            if published_date:
                _set_publication_date(existing, published_date)
            return existing, "unchanged"

    previous_id = None
    version_no = 1
    outcome = "created"
    if current is not None:
        current.is_current = False
        previous_id = current.id
        version_no = current.version_no + 1
        outcome = "modified"

    title = incoming_title
    published_date = raw.metadata.get("source_date")
    normalized_published_date = (
        extraction.normalize_unicode_text(str(published_date))[:80]
        if published_date else None
    )

    notice = Notice(
        kind="official",
        institution_id=institution.id,
        title=title,
        published_date=normalized_published_date,
        published_on=parse_publication_date(normalized_published_date),
        source_url=source_url,
        source_key=source_key,
        source_content_sha256=incoming_source_hash,
        extraction_quality=incoming_quality,
        source_state="active",
        source_last_seen_at=datetime.now(timezone.utc),
        version_no=version_no,
        is_current=True,
        previous_version_id=previous_id,
        retrieved_at=datetime.now(timezone.utc),
    )
    db.add(notice)
    db.flush()
    _apply_extraction(notice, result)
    _store_fields(db, notice, result)
    db.flush()
    if current is not None:
        alerts.notify_updated_notice(db, current, notice)
    else:
        alerts.notify_created_notice(db, notice)
    from finalsay.services.retrieval_index import invalidate_institution_index
    invalidate_institution_index(institution.id)
    return notice, outcome


def _apply_source_snapshot(db: Session, institution: Institution, adapter) -> int:
    """Mark missing current records removed only after a complete source scan."""
    if not getattr(adapter, "source_snapshot_complete", False):
        return 0
    observed_keys = {
        extraction.normalize_unicode_text(str(key))
        for key in getattr(adapter, "source_snapshot_keys", set())
        if key
    }
    if not observed_keys:
        # An empty parse can mean the portal changed its markup. Never infer
        # that the institution removed its whole catalogue from that alone.
        return 0
    rows = db.scalars(
        select(Notice).where(
            Notice.kind == "official",
            Notice.institution_id == institution.id,
            Notice.is_current.is_(True),
            Notice.source_key.is_not(None),
            Notice.extraction_quality != "issuer_submitted",
        )
    ).all()
    now = datetime.now(timezone.utc)
    removed = 0
    for notice in rows:
        if notice.source_key in observed_keys:
            notice.source_state = "active"
            notice.source_last_seen_at = now
            notice.source_removed_at = None
        elif notice.source_state != "removed":
            notice.source_state = "removed"
            notice.source_removed_at = now
            alerts.notify_source_removed(db, notice)
            removed += 1
    if removed > 0:
        from finalsay.services.retrieval_index import invalidate_institution_index
        invalidate_institution_index(institution.id)
    return removed


def _ingest_institution_notices(
    db: Session,
    *,
    institution: Institution,
    notices: list[RawNotice],
    supports_backfill: bool,
    backfill_next_cursor: str | None,
    backfill_complete: bool,
    source_snapshot_keys: set[str],
    source_snapshot_complete: bool,
    source_snapshot_cursor: str | None,
    not_modified_count: int = 0,
    student_board_keys: list[str] | None = None,
    provenance_days: set[str] | None = None,
) -> tuple[int, int, int, int]:
    """Upsert notices, snapshot removals, and backfill cursors for one institution."""
    created = modified = skipped = removed = 0
    source_days: set[str] = set()
    for raw in notices:
        _notice, outcome = upsert_official(db, raw, institution)
        attachment_url = raw.metadata.get("attachment_url")
        if attachment_url:
            _notice.source_document_url = str(attachment_url)[:1_000]
        if raw.metadata.get("source_etag"):
            _notice.source_etag = str(raw.metadata["source_etag"])[:500]
        if raw.metadata.get("source_last_modified"):
            _notice.source_last_modified = str(raw.metadata["source_last_modified"])[:200]
        if outcome == "created":
            created += 1
            source_days.add(_notice.created_at.strftime("%Y-%m-%d"))
        elif outcome == "modified":
            modified += 1
            source_days.add(_notice.created_at.strftime("%Y-%m-%d"))
        else:
            skipped += 1
    skipped += int(not_modified_count)

    if student_board_keys and institution.scrape_type == "thapar_html":
        # A 304 skips the PDF, not its position on the live board.
        from finalsay.adapters.live import _publication_date

        positions = {key: i for i, key in enumerate(student_board_keys)}
        db.flush()
        for row in db.scalars(select(Notice).where(
            Notice.institution_id == institution.id, Notice.kind == "official",
            Notice.is_current.is_(True),
        )):
            row.student_board_position = positions.get(row.source_key)
            if row.student_board_position is not None and not row.published_on:
                label = _publication_date(row.redacted_text or "")
                if label and parse_publication_date(label):
                    _set_publication_date(row, label)

    progress = None
    merged_keys = set(source_snapshot_keys)
    if supports_backfill:
        progress = db.get(ScrapeProgress, institution.id)
        if progress is None:
            progress = ScrapeProgress(institution_id=institution.id)
            db.add(progress)
            db.flush()
        try:
            prior_snapshot_keys = set(json.loads(progress.snapshot_keys_json or "[]"))
        except (TypeError, ValueError):
            prior_snapshot_keys = set()
        merged_keys = prior_snapshot_keys | merged_keys

    class _SnapshotView:
        pass

    snapshot_view = _SnapshotView()
    snapshot_view.source_snapshot_complete = source_snapshot_complete
    snapshot_view.source_snapshot_keys = merged_keys
    removed = _apply_source_snapshot(db, institution, snapshot_view)

    if supports_backfill:
        assert progress is not None
        progress.cursor = backfill_next_cursor
        progress.backfill_complete = bool(backfill_complete)
        if source_snapshot_complete:
            progress.snapshot_cursor = None
            progress.snapshot_keys_json = "[]"
            progress.snapshot_completed_at = datetime.now(timezone.utc)
        else:
            progress.snapshot_cursor = source_snapshot_cursor
            progress.snapshot_keys_json = json.dumps(sorted(merged_keys), ensure_ascii=False)
        progress.updated_at = datetime.now(timezone.utc)

    if provenance_days is not None:
        provenance_days.update(source_days)
    elif source_days:
        from finalsay.services.provenance import build_daily_merkle

        for day in sorted(source_days):
            build_daily_merkle(db, day)
    return created, modified, skipped, removed


def sync_institution_batch(db: Session, payload) -> dict:
    """Persist pre-fetched notices and ScrapeRun state for an active live institution."""
    institution = db.scalar(
        select(Institution).where(
            Institution.slug == payload.institution_slug,
            Institution.active.is_(True),
            Institution.scrape_enabled.is_(True),
            Institution.scrape_type != "fixture",
        )
    )
    if institution is None:
        raise ValueError(f"configured live institution {payload.institution_slug!r} not found")

    started_at = datetime.now(timezone.utc)
    complete = payload.status == "ok" and not payload.error
    raw_notices = [
        RawNotice(
            text=item.text,
            source_url=item.source_url,
            institution_slug=institution.slug,
            external_id=item.external_id,
            metadata=dict(item.metadata or {}),
        )
        for item in payload.notices if payload.status != "error"
    ]
    created, modified, skipped, removed = _ingest_institution_notices(
        db,
        institution=institution,
        notices=raw_notices,
        supports_backfill=complete and bool(payload.supports_backfill),
        backfill_next_cursor=payload.backfill_cursor,
        backfill_complete=bool(payload.backfill_complete),
        source_snapshot_keys=set(payload.snapshot_keys),
        student_board_keys=payload.student_board_keys if complete else None,
        source_snapshot_complete=complete and bool(payload.snapshot_complete),
        source_snapshot_cursor=payload.snapshot_cursor,
        not_modified_count=int(payload.not_modified_count),
    )
    found = int(payload.found or (len(raw_notices) + int(payload.not_modified_count)))
    error = payload.error[:4_000] if payload.error else None
    run_status = payload.status if payload.status in {"ok", "partial", "error"} else (
        ("partial" if found else "error") if error else "ok"
    )
    if run_status == "ok" and error:
        run_status = "partial" if found else "error"
    db.add(
        ScrapeRun(
            institution_id=institution.id,
            status=run_status,
            found=found,
            created=created,
            modified=modified,
            unchanged=skipped,
            error=error,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
        )
    )
    db.flush()
    return {
        "status": run_status,
        "institution_slug": institution.slug,
        "found": found,
        "created": created,
        "modified": modified,
        "skipped": skipped,
        "removed": removed,
    }


def fetch_all(
    db: Session,
    *,
    include_live_sources: bool = True,
    include_fixtures: bool = False,
    commit_each_source: bool = False,
    source_slugs: set[str] | None = None,
) -> dict:
    """Run configured sources and upsert notices by stable source identity.

    Fixture-backed fictional institutions are excluded by default and may only
    be included explicitly by isolated tests or the synthetic seed command.
    Idempotent for unchanged inputs. Returns per-institution outcomes.
    Scheduled callers may commit each institution separately so a later source
    failure or process restart does not discard earlier successful source work.
    """
    summary: dict = {"created": 0, "modified": 0, "skipped": 0, "removed": 0, "errors": 0, "institutions": []}
    provenance_days: set[str] = set()
    from finalsay.adapters.live import create_live_adapter

    adapters = []
    if include_fixtures:
        # This module is excluded from production images with the synthetic
        # sources and seed data. Live ingestion leaves this branch disabled.
        from finalsay.adapters.fixture_sources import get_fixture_adapters

        adapters.extend((adapter, None) for adapter in get_fixture_adapters())
    configured_sources = []
    if include_live_sources:
        from finalsay.config import get_settings

        source_query = select(Institution).where(
            Institution.active.is_(True),
            Institution.scrape_enabled.is_(True),
            Institution.scrape_type != "fixture",
        )
        if source_slugs is not None:
            source_query = source_query.where(Institution.slug.in_(source_slugs))
        else:
            remote_only = {
                s.strip()
                for s in (get_settings().remote_sync_only_slugs or "").split(",")
                if s.strip()
            }
            if remote_only:
                source_query = source_query.where(Institution.slug.not_in(remote_only))
        configured_sources = list(
            db.scalars(source_query.order_by(Institution.id)).all()
        )
    adapters.extend((None, source) for source in configured_sources)

    def commit_source_batch() -> None:
        if provenance_days:
            from finalsay.services.provenance import build_daily_merkle

            for day in sorted(provenance_days):
                build_daily_merkle(db, day)
            provenance_days.clear()
        db.commit()

    for adapter, configured_source in adapters:
        if configured_source is not None and adapter is None:
            try:
                adapter = create_live_adapter(configured_source)
                document_rows = db.execute(
                    select(
                        Notice.source_document_url,
                        Notice.source_etag,
                        Notice.source_last_modified,
                    ).where(
                        Notice.kind == "official",
                        Notice.institution_id == configured_source.id,
                        Notice.is_current.is_(True),
                        Notice.source_document_url.is_not(None),
                    )
                ).all()
                adapter.document_validators = {
                    url: {"etag": etag, "last_modified": last_modified}
                    for url, etag, last_modified in document_rows
                    if etag or last_modified
                }
                if getattr(adapter, "supports_backfill", False):
                    progress = db.get(ScrapeProgress, configured_source.id)
                    if progress is None:
                        progress = ScrapeProgress(institution_id=configured_source.id)
                        db.add(progress)
                        db.flush()
                    adapter.backfill_cursor = progress.cursor
                    adapter.backfill_complete = progress.backfill_complete
                    adapter.snapshot_cursor = progress.snapshot_cursor
            except Exception as exc:  # noqa: BLE001 - report source config failures
                error = f"{type(exc).__name__}: {str(exc)[:500]}"
                summary["errors"] += 1
                summary["institutions"].append({
                    "slug": configured_source.slug,
                    "name": configured_source.name,
                    "found": 0,
                    "created": 0,
                    "modified": 0,
                    "skipped": 0,
                    "removed": 0,
                    "status": "error",
                    "error": error,
                })
                db.add(ScrapeRun(
                    institution_id=configured_source.id,
                    status="error",
                    found=0,
                    created=0,
                    modified=0,
                    unchanged=0,
                    error=error,
                    started_at=datetime.now(timezone.utc),
                    completed_at=datetime.now(timezone.utc),
                ))
                if commit_each_source:
                    commit_source_batch()
                continue
        assert adapter is not None
        institution = configured_source or get_or_create_institution(
            db, adapter.slug, adapter.name, adapter.base_url
        )
        found = created = modified = skipped = removed = 0
        error = None
        started_at = datetime.now(timezone.utc)
        # Ensure any pending transaction is closed so SQLite is not locked during network I/O
        db.commit()
        try:
            notices = adapter.fetch()
            # Thapar's conditional PDF requests return no body for unchanged
            # documents (HTTP 304), but those entries are still present in
            # the successfully parsed listing and must be reflected in the
            # scrape counters.
            found = int(getattr(adapter, "source_listing_count", len(notices)))
            adapter_errors = getattr(adapter, "errors", [])
            if adapter_errors:
                error = " | ".join(str(item)[:250] for item in adapter_errors[:8])
            savepoint = None if commit_each_source else db.begin_nested()
            try:
                created, modified, skipped, removed = _ingest_institution_notices(
                    db,
                    institution=institution,
                    notices=notices,
                    supports_backfill=bool(
                        configured_source is not None and getattr(adapter, "supports_backfill", False)
                    ),
                    backfill_next_cursor=getattr(adapter, "backfill_next_cursor", None),
                    backfill_complete=bool(getattr(adapter, "backfill_complete", False)),
                    source_snapshot_keys=set(getattr(adapter, "source_snapshot_keys", set())),
                    source_snapshot_complete=not error and bool(getattr(adapter, "source_snapshot_complete", False)),
                    source_snapshot_cursor=getattr(adapter, "source_snapshot_cursor", None),
                    not_modified_count=int(getattr(adapter, "not_modified_count", 0)),
                    student_board_keys=getattr(adapter, "student_board_keys", None),
                    provenance_days=provenance_days,
                )
                if savepoint is not None:
                    savepoint.commit()
            except Exception:
                if savepoint is not None:
                    savepoint.rollback()
                raise
        except Exception as exc:  # keep other institution sources running
            error = f"{type(exc).__name__}: {str(exc)[:500]}"
            if commit_each_source:
                # Keep this source atomic while retaining prior source commits.
                db.rollback()
            created = modified = skipped = removed = 0
        status = ("partial" if found else "error") if error else "ok"
        summary["created"] += created
        summary["modified"] += modified
        summary["skipped"] += skipped
        summary["removed"] += removed
        summary["errors"] += int(error is not None)
        institution_result = {
            "institution_id": institution.id,
            "slug": adapter.slug,
            "name": adapter.name,
            "found": found,
            "created": created,
            "modified": modified,
            "skipped": skipped,
            "removed": removed,
            "status": status,
            "error": error,
        }
        summary["institutions"].append(institution_result)
        if configured_source is not None:
            db.add(ScrapeRun(
                institution_id=institution.id,
                status=status,
                found=found,
                created=created,
                modified=modified,
                unchanged=skipped,
                error=error,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
            ))
        if commit_each_source:
            commit_source_batch()
    if provenance_days:
        from finalsay.services.provenance import build_daily_merkle

        for day in sorted(provenance_days):
            build_daily_merkle(db, day)
    return summary


def create_submission(
    db: Session,
    *,
    text: str | None = None,
    pdf_bytes: bytes | None = None,
    image_bytes: bytes | None = None,
    institution_id: int | None = None,
    submitted_by: int | None = None,
) -> Notice:
    """Extract a student submission and persist it as a ``submission`` notice."""
    result = extraction.extract(text=text, pdf_bytes=pdf_bytes, image_bytes=image_bytes)
    title = _extract_title(result.redacted_text)
    normalized_text = result.redacted_text or ""
    has_uploaded_file = pdf_bytes is not None or image_bytes is not None
    looks_like_typed_claim = extraction.looks_like_typed_claim(
        normalized_text, title=title
    )
    notice = Notice(
        kind="submission",
        institution_id=institution_id,
        submitted_by=submitted_by,
        title=title,
        submission_mode="document" if has_uploaded_file or not looks_like_typed_claim else "claim",
        extraction_quality="student_submitted",
        retrieved_at=datetime.now(timezone.utc),
    )
    db.add(notice)
    db.flush()
    _apply_extraction(notice, result)
    _store_fields(db, notice, result)
    db.flush()
    return notice


def publish_official(
    db: Session,
    *,
    text: str,
    institution: Institution,
    source_url: str | None = None,
    source_key: str | None = None,
    title: str | None = None,
    published_date: str | None = None,
) -> Notice:
    """Publish an issuer-provided official notice (extraction + content hash)."""
    raw = RawNotice(
        text=text,
        source_url=source_url or "",
        institution_slug=institution.slug,
        external_id=source_key,
        metadata={
            "extraction_quality": "issuer_submitted",
            "title": title,
            "source_date": published_date,
        },
    )
    notice, _created = upsert_official(db, raw, institution)
    return notice


def revise_official(
    db: Session,
    *,
    notice: Notice,
    text: str,
    title: str | None = None,
    source_url: str | None = None,
    published_date: str | None = None,
) -> Notice:
    """Create a new current version of an admin-managed official notice."""
    if notice.kind != "official" or not notice.is_current or notice.institution is None:
        raise ValueError("only a current official notice can be revised")
    stable_key = (
        notice.source_key
        or notice.source_url
        or f"admin-record:{notice.institution_id}:{notice.id}"
    )
    if notice.source_key is None:
        notice.source_key = stable_key
        db.flush()
    return publish_official(
        db,
        text=text,
        institution=notice.institution,
        source_url=source_url if source_url is not None else notice.source_url,
        source_key=stable_key,
        title=title if title is not None else notice.title,
        published_date=published_date if published_date is not None else notice.published_date,
    )
