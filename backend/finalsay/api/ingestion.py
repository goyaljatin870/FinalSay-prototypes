"""Ingestion API (module 1, design.md section 4).

- ``POST /api/ingest/submit``: a student submits a notice as a multipart file
  (image/pdf) OR JSON ``{text}``. Runs extraction -> provenance hash ->
  comparison and returns the classified result. Image input with no OCR engine
  degrades to HTTP 422 asking for pasted text (graceful degradation, R2.1).
- ``POST /api/ingest/fetch`` (admin): runs the three institution adapters
  synchronously and upserts official notices by content hash (idempotent).
- ``GET/POST /api/ingest/sources`` (admin): CRUD over ``institution`` rows.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import io
import logging
import sys

from PIL import Image, UnidentifiedImageError

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finalsay.auth import enforce_heavy_rate_limit, get_current_user, require_role
from finalsay.config import get_settings
from finalsay.db import get_db
from finalsay.models import (
    ApplicationSetting,
    CategoryFollow,
    Institution,
    IssuerMembership,
    Notice,
    NoticeDocumentExtraction,
    RelationEdge,
    ReviewCase,
    ScrapeProgress,
    ScrapeRun,
    ScrapeScheduleState,
    User,
)
from finalsay.schemas import (
    ComparisonResponse,
    ExtractPreviewResponse,
    FetchResponse,
    InstitutionCreate,
    InstitutionOut,
    InstitutionUpdate,
    ScrapeScheduleOut,
    ScrapeScheduleUpdate,
    ScrapeRunOut,
    SyncInstitutionBatchRequest,
    SyncInstitutionBatchResponse,
)
from finalsay.services import comparison, extraction, ingestion
from finalsay.services.extraction import InvalidDocumentError, OcrUnavailable

router = APIRouter(prefix="/api/ingest", tags=["ingestion"])
logger = logging.getLogger(__name__)
_SCRAPE_INTERVAL_SETTING = "scrape_interval_seconds"

_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"}
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_PDF_TYPES = {"application/pdf"}
_ALLOWED_UPLOAD_EXTENSIONS = {".pdf", *_IMAGE_EXTENSIONS}
_DANGEROUS_UPLOAD_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".sh", ".ps1", ".msi", ".dll",
    ".js", ".mjs", ".cjs", ".html", ".htm", ".svg", ".php",
    ".py", ".jar", ".zip", ".rar", ".7z",
}
MAX_SUBMISSION_UPLOAD_BYTES = 20_000_000


def _validate_upload_filename(raw_filename: str | None, content_type: str) -> str:
    """Validate and normalize an uploaded filename to block traversal and polyglots."""
    if not raw_filename:
        return ""
    cleaned = raw_filename.strip()
    if "\x00" in cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid filename.",
        )
    parts = [p.lower() for p in cleaned.split(".") if p]
    if len(parts) > 1:
        suffixes = [f".{part}" for part in parts[1:]]
        final_ext = suffixes[-1]
        penultimate_ext = suffixes[-2] if len(suffixes) >= 2 else ""
        _DOUBLE_EXT_BLOCKED = {".exe", ".bat", ".cmd", ".com", ".msi", ".scr", ".ps1", ".vbs", ".dll", ".js", ".jar", ".php", ".py", ".rb", ".svg", ".html", ".htm", ".xhtml", ".xml"}
        if final_ext in _DANGEROUS_UPLOAD_EXTENSIONS or penultimate_ext in _DOUBLE_EXT_BLOCKED:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="Unsupported or executable file extension.",
            )
        if final_ext not in _ALLOWED_UPLOAD_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="Unsupported file type; upload a PDF or image, or paste text.",
            )
        if content_type in _PDF_TYPES and final_ext != ".pdf":
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="Uploaded filename does not match application/pdf.",
            )
        if content_type in _IMAGE_TYPES and final_ext not in _IMAGE_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="Uploaded filename does not match image media type.",
            )
    return raw_filename.strip()


def _schedule_state(db: Session) -> ScrapeScheduleState:
    state = db.get(ScrapeScheduleState, 1)
    if state is None:
        state = ScrapeScheduleState(
            id=1,
            status="idle",
            next_scheduled_at=datetime.now(timezone.utc),
        )
        db.add(state)
        db.flush()
    return state


_ALLOWED_PILLOW_FORMATS = {"PNG", "JPEG", "GIF", "WEBP"}


def _parse_upload_document(file: UploadFile) -> tuple[bytes | None, bytes | None, str]:
    """Read, size-cap, extension-validate, and magic-check an uploaded PDF/image."""
    data = file.file.read(MAX_SUBMISSION_UPLOAD_BYTES + 1)
    if len(data) > MAX_SUBMISSION_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Uploaded file exceeds the 20 MB limit.",
        )
    content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    safe_filename = _validate_upload_filename(file.filename, content_type)
    filename_lower = safe_filename.lower()
    generic_mime = content_type in {"", "application/octet-stream"}
    if content_type in _PDF_TYPES or (generic_mime and filename_lower.endswith(".pdf")):
        if not data.lstrip().startswith(b"%PDF-"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Uploaded file does not appear to be a valid PDF document.",
            )
        return data, None, "application/pdf"
    if content_type in _IMAGE_TYPES or (
        generic_mime and filename_lower.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp"))
    ):
        try:
            if Image.MAX_IMAGE_PIXELS is None or Image.MAX_IMAGE_PIXELS > 40_000_000:
                Image.MAX_IMAGE_PIXELS = 40_000_000
            with Image.open(io.BytesIO(data)) as img:
                img_format = (img.format or "").upper()
                if img_format not in _ALLOWED_PILLOW_FORMATS:
                    raise HTTPException(
                        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                        detail="Unsupported image format; upload PNG, JPEG, GIF, or WEBP.",
                    )
                img.verify()
        except HTTPException:
            raise
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Uploaded file is not a valid image document.",
            ) from exc
        normalized_mime = content_type if content_type in _IMAGE_TYPES else f"image/{img_format.lower()}"
        return None, data, normalized_mime
    raise HTTPException(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        detail="Unsupported file type; upload a PDF or image, or paste text.",
    )


@router.post(
    "/extract-preview",
    response_model=ExtractPreviewResponse,
    dependencies=[Depends(enforce_heavy_rate_limit)],
)
def extract_preview(
    file: UploadFile = File(...),
    current_user: User = Depends(require_role("student", "admin")),
) -> ExtractPreviewResponse:
    """Run text extraction/OCR + GC-5 redaction for preview/editing without saving to DB."""
    _ = current_user
    pdf_bytes, image_bytes, _mime = _parse_upload_document(file)
    try:
        res = extraction.extract(pdf_bytes=pdf_bytes, image_bytes=image_bytes)
    except OcrUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    except (InvalidDocumentError, OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc) or "Could not read text from the uploaded document.",
        ) from exc
    cleaned = (res.redacted_text or "").strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No readable text was extracted from this document. Try a clearer image or paste text directly.",
        )
    return ExtractPreviewResponse(
        redacted_text=cleaned,
        fields={k: v[0] for k, v in res.fields.items() if v and v[0]},
        char_count=len(cleaned),
        source_mode="pdf" if pdf_bytes is not None else "ocr_image",
    )


# Submitting a notice for verification is a Student action in the scope note.
# We gate it to ``student`` (the primary actor) plus ``admin`` (operational
# override / demo convenience) rather than any authenticated role, keeping the
# per-actor route model consistent. Reviewers and issuers have their own routes.
@router.post(
    "/submit",
    response_model=ComparisonResponse,
    dependencies=[Depends(enforce_heavy_rate_limit)],
)
def submit(
    text: str | None = Form(default=None),
    institution_id: int | None = Form(default=None),
    file: UploadFile | None = File(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("student", "admin")),
) -> ComparisonResponse:
    """Ingest a student submission (upload or paste) and classify it."""
    has_text = bool(text and text.strip())
    if file is None and not has_text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide either a file (pdf/image) or pasted text.",
        )
    if file is not None and has_text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Submit either pasted notice text or an uploaded file, not both.",
        )
    if text is not None and len(text) > 100_000:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Pasted notice text exceeds the 100,000 character limit.",
        )
    effective_text = text if has_text else None

    # Student verification always uses the college saved on the account. The
    # form cannot silently select a different institution; admins retain the
    # previous operational override behavior.
    available_institutions = list(
        db.scalars(
            select(Notice.institution_id)
            .join(Institution, Institution.id == Notice.institution_id)
            .where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Institution.active.is_(True),
                Institution.scrape_type != "fixture",
            )
            .distinct()
        ).all()
    )
    if current_user.role == "student":
        if current_user.institution_id is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Choose your college before submitting a notice.",
            )
        if institution_id is not None and institution_id != current_user.institution_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Student submissions must use the college saved on the account.",
            )
        institution_id = current_user.institution_id
        if institution_id not in available_institutions:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="No current official notices are available for your college yet.",
            )
    elif institution_id is None:
        if len(available_institutions) == 1:
            institution_id = available_institutions[0]
        elif len(available_institutions) > 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Select your institution so the notice is compared only with its official notices.",
            )
    else:
        institution = db.get(Institution, institution_id)
        if institution is None or not institution.active or institution.scrape_type == "fixture":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Select an active institution with official notice sources.",
            )
        if institution_id not in available_institutions:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="No current official notices are available for that institution yet.",
            )

    pdf_bytes: bytes | None = None
    image_bytes: bytes | None = None

    if file is not None:
        pdf_bytes, image_bytes, _upload_mime = _parse_upload_document(file)
    try:
        submission = ingestion.create_submission(
            db,
            text=effective_text,
            pdf_bytes=pdf_bytes,
            image_bytes=image_bytes,
            institution_id=institution_id,
            submitted_by=current_user.id,
        )
        outcome = comparison.classify_submission(db, submission)
        db.commit()
    except OcrUnavailable as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except InvalidDocumentError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc) or "Uploaded document could not be processed.",
        ) from exc
    except Exception:
        db.rollback()
        raise

    # Archive ONLY the GC-5 redacted UTF-8 text artifact in Azure Blob Storage,
    # never raw uploaded documents that may contain unredacted PII.
    if file is not None and (pdf_bytes is not None or image_bytes is not None) and submission.redacted_text:
        from finalsay.services.azure_storage import upload_submission_artifact

        redacted_bytes = submission.redacted_text.encode("utf-8")
        upload_submission_artifact(
            submission_id=submission.id,
            sha256_hex=submission.sha256 or hashlib.sha256(redacted_bytes).hexdigest(),
            content_type="text/plain; charset=utf-8",
            payload=redacted_bytes,
        )

    from finalsay.api.comparison import build_comparison_response

    return build_comparison_response(db, submission, outcome=outcome)


@router.get("/submissions/{submission_id}/result", response_model=ComparisonResponse)
def get_submission_result(
    submission_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ComparisonResponse:
    """Return the persisted comparison so a refreshed result is never stale."""
    submission = db.get(Notice, submission_id)
    if submission is None or submission.kind != "submission":
        raise HTTPException(status_code=404, detail="submission not found")
    if current_user.role == "student" and submission.submitted_by != current_user.id:
        raise HTTPException(status_code=404, detail="submission not found")
    if current_user.role not in {"student", "admin", "reviewer"}:
        raise HTTPException(status_code=403, detail="role cannot view comparison results")

    edge = db.scalar(
        select(RelationEdge)
        .where(RelationEdge.src_notice_id == submission.id)
        .order_by(RelationEdge.created_at.desc(), RelationEdge.id.desc())
        .limit(1)
    )
    if edge is None:
        raise HTTPException(status_code=404, detail="comparison result not found")

    candidate = db.get(Notice, edge.dst_notice_id)
    if candidate is not None and candidate.id == submission.id:
        candidate = None
    if candidate is not None:
        supplemental = db.scalars(
            select(NoticeDocumentExtraction.extracted_text)
            .where(NoticeDocumentExtraction.notice_id == candidate.id)
            .order_by(NoticeDocumentExtraction.extracted_at.desc())
        ).all()
        candidate.supplemental_extracted_text = "\n\n".join(t for t in supplemental if t) or None
    review_case = db.scalar(
        select(ReviewCase)
        .where(ReviewCase.edge_id == edge.id)
        .order_by(ReviewCase.id.desc())
        .limit(1)
    )
    from finalsay.api.comparison import build_comparison_response

    return build_comparison_response(
        db,
        submission,
        candidate=candidate,
        edge=edge,
        review_case=review_case,
    )


def _require_live_polling() -> None:
    if not get_settings().live_polling_allowed:
        raise HTTPException(status_code=503, detail="Live polling is disabled in offline mode")


@router.post(
    "/fetch",
    response_model=FetchResponse,
    dependencies=[Depends(require_role("admin"))],
)
def fetch(db: Session = Depends(get_db)) -> FetchResponse:
    """Run all adapters and upsert official notices by content hash (idempotent)."""
    _require_live_polling()
    from finalsay.services.scrape_runtime import (
        _configured_interval_seconds,
        acquire_scrape_slot,
        recompute_schedule_state_from_latest_runs,
        record_schedule_result,
        record_schedule_running,
        release_scrape_slot,
        trigger_remote_poller_sync,
    )

    try:
        acquired = acquire_scrape_slot()
    except Exception as exc:  # noqa: BLE001 - fail closed if distributed coordination fails
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="source-poll coordination is unavailable",
        ) from exc
    if not acquired:
        raise HTTPException(status_code=409, detail="a source poll is already running")
    try:
        record_schedule_running(db)
        db.commit()
        summary = ingestion.fetch_all(db, include_fixtures=False)
        settings = get_settings()
        interval = _configured_interval_seconds(settings.scrape_interval_seconds)
        record_schedule_result(db, summary, None, interval, logger)
        db.commit()
        if (settings.remote_poller_url or "").strip() and (settings.cron_secret or "").strip():
            # Transaction was just committed above so SQLite holds no write lock
            # while the India poller posts back to /api/ingest/sync.
            db.expire_all()
            remote_summary = trigger_remote_poller_sync(logger)
            if isinstance(remote_summary, dict):
                for item in remote_summary.get("results") or []:
                    if isinstance(item, dict):
                        summary["created"] += int(item.get("created") or 0)
                        summary["modified"] += int(item.get("modified") or 0)
                        summary["skipped"] += int(item.get("skipped") or 0)
                if remote_summary.get("had_errors"):
                    summary["errors"] = int(summary.get("errors") or 0) + 1
            recompute_schedule_state_from_latest_runs(db, interval)
            db.commit()
        return FetchResponse(**summary)
    except Exception as exc:
        db.rollback()
        try:
            state = _schedule_state(db)
            state.status = "idle"
            state.last_error = str(exc)[:500]
            db.commit()
        except Exception:
            db.rollback()
        raise
    finally:
        release_scrape_slot()


@router.post(
    "/fetch/start",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_role("admin"))],
)
def fetch_start() -> dict[str, object]:
    """Start polling all configured sources in the background and return immediately."""
    _require_live_polling()
    from finalsay.services.scrape_runtime import (
        _configured_interval_seconds,
        start_background_scrape,
    )

    interval = _configured_interval_seconds(get_settings().scrape_interval_seconds)
    started = start_background_scrape(interval, logger)
    if not started:
        raise HTTPException(status_code=409, detail="a source poll is already running")
    return {
        "started": True,
        "status": "running",
        "message": "Source poll started in the background.",
    }


@router.get(
    "/schedule",
    response_model=ScrapeScheduleOut,
    dependencies=[Depends(require_role("admin"))],
)
def get_scrape_schedule(db: Session = Depends(get_db)) -> ScrapeScheduleOut:
    """Return the persistent interval and the durable scheduler state."""
    from finalsay.services.scrape_runtime import is_scrape_running

    if not get_settings().live_polling_allowed:
        return ScrapeScheduleOut(interval_seconds=0, status="offline")
    setting = db.get(ApplicationSetting, _SCRAPE_INTERVAL_SETTING)
    interval = get_settings().scrape_interval_seconds
    if setting is not None:
        try:
            interval = int(setting.value)
        except ValueError:
            logger.warning("Ignoring invalid scrape_interval_seconds value %r", setting.value)
    state = _schedule_state(db)
    if state.status == "running" and not is_scrape_running():
        state.status = "idle"
    db.commit()
    return ScrapeScheduleOut(
        interval_seconds=interval,
        status=state.status,
        last_attempted_at=state.last_attempted_at,
        last_completed_at=state.last_completed_at,
        last_success_at=getattr(state, "last_success_at", None),
        next_scheduled_at=state.next_scheduled_at,
        last_error=state.last_error,
    )


@router.put(
    "/schedule",
    response_model=ScrapeScheduleOut,
    dependencies=[Depends(require_role("admin"))],
)
def set_scrape_schedule(
    payload: ScrapeScheduleUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> ScrapeScheduleOut:
    """Persist an interval and reschedule the durable poll job."""
    _require_live_polling()
    setting = db.get(ApplicationSetting, _SCRAPE_INTERVAL_SETTING)
    previous_interval = get_settings().scrape_interval_seconds
    if setting is None:
        setting = ApplicationSetting(
            key=_SCRAPE_INTERVAL_SETTING,
            value=str(payload.interval_seconds),
        )
        db.add(setting)
    else:
        try:
            previous_interval = int(setting.value)
        except ValueError:
            previous_interval = 0
        setting.value = str(payload.interval_seconds)
    state = _schedule_state(db)
    if state.status != "running":
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        # Enabling auto-polling from paused should run immediately rather than waiting a full cycle.
        state.next_scheduled_at = (
            now
            if previous_interval <= 0 and payload.interval_seconds > 0
            else now + timedelta(seconds=payload.interval_seconds)
        )
        state.status = "idle"
    db.commit()
    db.refresh(state)
    if get_settings().enable_background_scheduler:
        stop_event = getattr(request.app.state, "scrape_stop_event", None)
        app_logger = getattr(request.app.state, "scrape_logger", logger)
        if stop_event is not None:
            from finalsay.services.scrape_runtime import ensure_scheduler_started

            ensure_scheduler_started(stop_event, payload.interval_seconds, app_logger)
    return ScrapeScheduleOut(
        interval_seconds=payload.interval_seconds,
        status=state.status,
        last_attempted_at=state.last_attempted_at,
        last_completed_at=state.last_completed_at,
        last_success_at=getattr(state, "last_success_at", None),
        next_scheduled_at=state.next_scheduled_at,
        last_error=state.last_error,
    )


def _authorize_cron_or_admin(request: Request, db: Session) -> None:
    """Authenticate an operator or automation caller via X-Cron-Secret or admin JWT."""
    import secrets as _secrets

    settings = get_settings()
    cron_header = request.headers.get("X-Cron-Secret") or ""
    authorized_by_secret = bool(
        settings.cron_secret
        and _secrets.compare_digest(
            cron_header.encode("utf-8"),
            settings.cron_secret.encode("utf-8"),
        )
    )
    if authorized_by_secret:
        return
    auth_header = request.headers.get("Authorization") or ""
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cron secret or admin authorization required.",
        )
    from finalsay.auth import get_current_user

    token = auth_header.split(" ", 1)[1].strip()
    user = get_current_user(token=token, db=db)
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin authorization required.",
        )


@router.post("/cron")
def trigger_scheduled_cron_poll(
    request: Request,
    background_tasks: BackgroundTasks,
    force: bool = False,
    wait: bool = True,
    db: Session = Depends(get_db),
) -> dict:
    """Run one due scheduled poll synchronously for external cron triggers (e.g. GitHub Actions)."""
    _authorize_cron_or_admin(request, db)
    settings = get_settings()

    _require_live_polling()
    setting = db.get(ApplicationSetting, _SCRAPE_INTERVAL_SETTING)
    interval = settings.scrape_interval_seconds
    if setting is not None:
        try:
            interval = int(setting.value)
        except ValueError:
            pass
    if interval <= 0 and not force:
        return {"status": "paused", "interval_seconds": 0}
    effective_interval = interval if interval > 0 else 3600

    from finalsay.services.scrape_runtime import is_scrape_running, run_scheduled_poll_cycle

    app_logger = getattr(request.app.state, "scrape_logger", logger)
    if not wait:
        if is_scrape_running():
            return {"status": "busy", "interval_seconds": effective_interval}
        background_tasks.add_task(
            run_scheduled_poll_cycle,
            effective_interval,
            app_logger,
            force=force,
        )
        return {"status": "accepted", "interval_seconds": effective_interval}
    try:
        return run_scheduled_poll_cycle(effective_interval, app_logger, force=force)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cron poll cycle failed cleanly: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Scheduled source poll could not run right now.",
        ) from exc


@router.get("/sync/targets")
def get_sync_targets(
    request: Request,
    slugs: str | None = None,
    db: Session = Depends(get_db),
) -> list[dict[str, object]]:
    """Return active live institution adapter configs and cache validators for remote pollers."""
    _authorize_cron_or_admin(request, db)
    query = (
        select(Institution)
        .where(
            Institution.active.is_(True),
            Institution.scrape_enabled.is_(True),
            Institution.scrape_type != "fixture",
        )
        .order_by(Institution.id)
    )
    if slugs:
        requested = {s.strip() for s in slugs.split(",") if s.strip()}
        if requested:
            query = query.where(Institution.slug.in_(requested))
    sources = list(db.scalars(query).all())
    targets: list[dict[str, object]] = []
    for source in sources:
        progress = db.get(ScrapeProgress, source.id)
        doc_rows = db.execute(
            select(
                Notice.source_document_url,
                Notice.source_etag,
                Notice.source_last_modified,
            ).where(
                Notice.kind == "official",
                Notice.institution_id == source.id,
                Notice.is_current.is_(True),
                Notice.source_document_url.is_not(None),
            )
        ).all()
        validators = {
            url: {"etag": etag, "last_modified": last_modified}
            for url, etag, last_modified in doc_rows
            if etag or last_modified
        }
        targets.append({
            "slug": source.slug,
            "name": source.name,
            "source_url": source.source_url,
            "scrape_type": source.scrape_type,
            "backfill_cursor": progress.cursor if progress else None,
            "backfill_complete": bool(progress.backfill_complete) if progress else False,
            "snapshot_cursor": progress.snapshot_cursor if progress else None,
            "document_validators": validators,
        })
    return targets


@router.post("/sync", response_model=SyncInstitutionBatchResponse)
def sync_institution_notices(
    payload: SyncInstitutionBatchRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> SyncInstitutionBatchResponse:
    """Ingest pre-fetched notices from an authorized remote Azure/India scraper."""
    _authorize_cron_or_admin(request, db)
    _require_live_polling()
    from finalsay.services.scrape_runtime import (
        _configured_interval_seconds,
        recompute_schedule_state_from_latest_runs,
    )

    try:
        result = ingestion.sync_institution_batch(db, payload)
        interval = _configured_interval_seconds(get_settings().scrape_interval_seconds)
        schedule_info = recompute_schedule_state_from_latest_runs(db, interval)
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise

    return SyncInstitutionBatchResponse(
        **result,
        schedule_status=str(schedule_info["status"]),
        failed_sources=list(schedule_info["failed_sources"]),
        last_success_at=schedule_info["last_success_at"],
    )


def build_institution_outputs(db: Session, sources: list[Institution]) -> list[dict]:
    quality_rows = db.execute(
        select(
            Notice.institution_id,
            Notice.extraction_quality,
            func.count(),
            func.max(Notice.created_at),
        )
        .where(
            Notice.kind == "official",
            Notice.is_current.is_(True),
            Notice.institution_id.is_not(None),
        )
        .group_by(Notice.institution_id, Notice.extraction_quality)
    ).all()
    quality_counts: dict[int, dict[str, int]] = {}
    latest_notice_dates: dict[int, object] = {}
    for inst_id, quality, count, max_created_at in quality_rows:
        counts = quality_counts.setdefault(inst_id, {})
        counts[quality or "unknown"] = int(count)
        if max_created_at is not None:
            previous = latest_notice_dates.get(inst_id)
            if previous is None or max_created_at > previous:
                latest_notice_dates[inst_id] = max_created_at

    source_ids = [source.id for source in sources]
    progress_map: dict[int, ScrapeProgress] = {}
    latest_success_map: dict[int, ScrapeRun] = {}
    if source_ids:
        for row in db.scalars(
            select(ScrapeProgress).where(ScrapeProgress.institution_id.in_(source_ids))
        ):
            progress_map[row.institution_id] = row
        for run in db.scalars(
            select(ScrapeRun)
            .where(
                ScrapeRun.institution_id.in_(source_ids),
                ScrapeRun.status.in_(("ok", "partial")),
                ScrapeRun.completed_at.is_not(None),
            )
            .order_by(ScrapeRun.completed_at.desc(), ScrapeRun.id.desc())
        ):
            if run.institution_id not in latest_success_map:
                latest_success_map[run.institution_id] = run

    return [
        _institution_out(
            db,
            source,
            quality_counts=quality_counts.get(source.id, {}),
            latest_notice_created_at=latest_notice_dates.get(source.id),
            progress=progress_map.get(source.id),
            latest_success=latest_success_map.get(source.id),
            prefetched=True,
        )
        for source in sources
    ]


def _institution_out(
    db: Session,
    source: Institution,
    *,
    quality_counts: dict[str, int] | None = None,
    latest_notice_created_at: object | None = None,
    progress: ScrapeProgress | None = None,
    latest_success: ScrapeRun | None = None,
    prefetched: bool = False,
) -> dict:
    if quality_counts is None:
        rows = db.execute(
            select(Notice.extraction_quality, func.count(), func.max(Notice.created_at))
            .where(
                Notice.kind == "official",
                Notice.is_current.is_(True),
                Notice.institution_id == source.id,
            )
            .group_by(Notice.extraction_quality)
        ).all()
        source_quality = {(quality or "unknown"): int(count) for quality, count, _max_dt in rows}
        latest_notice_created_at = max(
            (max_dt for _q, _c, max_dt in rows if max_dt is not None),
            default=None,
        )
    else:
        source_quality = quality_counts
    if not prefetched:
        progress = db.get(ScrapeProgress, source.id)
        latest_success = db.scalar(
            select(ScrapeRun)
            .where(
                ScrapeRun.institution_id == source.id,
                ScrapeRun.status.in_(("ok", "partial")),
                ScrapeRun.completed_at.is_not(None),
            )
            .order_by(ScrapeRun.completed_at.desc(), ScrapeRun.id.desc())
            .limit(1)
        )
    return {
        "id": source.id,
        "name": source.name,
        "slug": source.slug,
        "source_url": source.source_url,
        "scrape_type": source.scrape_type,
        "scrape_enabled": source.scrape_enabled,
        "active": source.active,
        "backfill_complete": progress.backfill_complete if progress else False,
        "backfill_cursor": progress.cursor if progress else None,
        "last_successful_fetch": latest_success.completed_at if latest_success else None,
        "last_successful_created": latest_success.created if latest_success else 0,
        "last_successful_modified": latest_success.modified if latest_success else 0,
        "last_successful_unchanged": latest_success.unchanged if latest_success else 0,
        "latest_notice_created_at": latest_notice_created_at,
        "current_notice_count": sum(source_quality.values()),
        "extracted_count": source_quality.get("extracted", 0),
        "listing_only_count": source_quality.get("listing_only", 0),
        "unextractable_count": source_quality.get("unextractable", 0),
        "unknown_extraction_count": sum(
            count for quality, count in source_quality.items()
            if quality not in {"extracted", "listing_only", "unextractable"}
        ),
    }


@router.get(
    "/sources",
    response_model=list[InstitutionOut],
    dependencies=[Depends(require_role("admin"))],
)
def list_sources(
    db: Session = Depends(get_db),
) -> list[dict]:
    sources = list(
        db.scalars(
            select(Institution)
            .where(Institution.scrape_type != "fixture")
            .order_by(Institution.id)
        ).all()
    )
    return build_institution_outputs(db, sources)


@router.post(
    "/sources",
    response_model=InstitutionOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_role("admin"))],
)
def create_source(
    payload: InstitutionCreate, db: Session = Depends(get_db)
) -> dict:
    from finalsay.adapters.live import SourceFetchError, validate_scrape_config

    try:
        validate_scrape_config(payload.scrape_type, payload.source_url, resolve_host=False)
    except SourceFetchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    existing = db.scalar(
        select(Institution).where(Institution.slug == payload.slug)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"institution slug '{payload.slug}' already exists",
        )
    institution = Institution(
        name=payload.name,
        slug=payload.slug,
        source_url=payload.source_url,
        scrape_type=payload.scrape_type,
        scrape_enabled=payload.scrape_enabled,
        active=payload.active,
    )
    db.add(institution)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"institution '{payload.slug}' conflicts with an existing source",
        ) from exc
    db.refresh(institution)
    return _institution_out(db, institution, quality_counts={})


@router.put(
    "/sources/{institution_id}",
    response_model=InstitutionOut,
    dependencies=[Depends(require_role("admin"))],
)
def update_source(
    institution_id: int,
    payload: InstitutionUpdate,
    db: Session = Depends(get_db),
) -> dict:
    from finalsay.adapters.live import SourceFetchError, validate_scrape_config

    institution = db.get(Institution, institution_id)
    if institution is None:
        raise HTTPException(status_code=404, detail="institution source not found")
    updates = payload.model_dump(exclude_unset=True)
    for required_field in ("name", "scrape_type", "scrape_enabled", "active"):
        if required_field in updates and updates[required_field] is None:
            raise HTTPException(
                status_code=422,
                detail=f"{required_field} cannot be null",
            )
    scrape_type = updates.get("scrape_type", institution.scrape_type)
    source_url = updates.get("source_url", institution.source_url)
    try:
        validate_scrape_config(scrape_type, source_url, resolve_host=False)
    except SourceFetchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    for key, value in updates.items():
        setattr(institution, key, value)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="institution update conflicts with an existing source",
        ) from exc
    db.refresh(institution)
    return _institution_out(db, institution)


@router.delete(
    "/sources/{institution_id}",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_role("admin"))],
)
def delete_source(
    institution_id: int,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    institution = db.get(Institution, institution_id)
    if institution is None:
        raise HTTPException(status_code=404, detail="institution source not found")
    notice_count = db.scalar(
        select(func.count(Notice.id)).where(Notice.institution_id == institution_id)
    ) or 0
    other_refs = (
        (db.scalar(select(func.count(ScrapeRun.id)).where(ScrapeRun.institution_id == institution_id)) or 0)
        + (db.scalar(select(func.count(User.id)).where(User.institution_id == institution_id)) or 0)
        + (db.scalar(select(func.count(IssuerMembership.id)).where(IssuerMembership.institution_id == institution_id)) or 0)
        + (db.scalar(select(func.count(CategoryFollow.id)).where(CategoryFollow.institution_id == institution_id)) or 0)
    )
    if notice_count > 0 or other_refs > 0:
        institution.active = False
        institution.scrape_enabled = False
        db.commit()
        if notice_count > 0:
            return {
                "status": "deactivated",
                "message": f"Source '{institution.slug}' deactivated ({notice_count} notices preserved).",
            }
        return {
            "status": "deactivated",
            "message": f"Source '{institution.slug}' deactivated (referenced history preserved).",
        }
    db.execute(delete(ScrapeProgress).where(ScrapeProgress.institution_id == institution_id))
    db.delete(institution)
    db.commit()
    return {"status": "deleted", "message": f"Source '{institution.slug}' deleted."}


@router.get(
    "/runs",
    response_model=list[ScrapeRunOut],
    dependencies=[Depends(require_role("admin"))],
)
def list_scrape_runs(db: Session = Depends(get_db)) -> list[ScrapeRun]:
    return list(db.scalars(select(ScrapeRun).order_by(ScrapeRun.id.desc()).limit(50)).all())
