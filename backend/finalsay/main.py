"""FastAPI application factory: logging, middleware, routers, table creation."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
import sys
from threading import Event
import time

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from finalsay import __version__

from finalsay.api import auth as auth_api
from finalsay.api import alerts as alerts_api
from finalsay.api import admin_notices as admin_notices_api
from finalsay.api import admin_users as admin_users_api
from finalsay.api import benchmark_admin as benchmark_admin_api
from finalsay.api import comparison as comparison_api
from finalsay.api import ingestion as ingestion_api
from finalsay.api import institutions as institutions_api
from finalsay.api import issuer as issuer_api
from finalsay.api import issuer_memberships as issuer_memberships_api
from finalsay.api import notices as notices_api
from finalsay.api import provenance as provenance_api
from finalsay.api import reviewer as reviewer_api
from finalsay.config import get_settings
from finalsay.db import engine, get_db
from finalsay.logging_conf import configure_logging
from finalsay.migrations import initialize_database
from finalsay.schemas import HealthResponse

# Import models so their tables register on Base.metadata before create_all.
from finalsay import models  # noqa: F401


def create_app() -> FastAPI:
    logger = configure_logging()
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from finalsay.db import SessionLocal
        from finalsay.models import ApplicationSetting
        from finalsay.services.scrape_runtime import ensure_scheduler_started

        interval = 0
        if settings.enable_background_scheduler and settings.live_polling_allowed:
            interval = settings.scrape_interval_seconds
            with SessionLocal() as db:
                setting = db.get(ApplicationSetting, "scrape_interval_seconds")
                if setting is not None:
                    try:
                        saved = int(setting.value)
                        if saved > 0:
                            interval = saved
                    except ValueError:
                        logger.warning(
                            "Ignoring invalid scrape_interval_seconds setting %r",
                            setting.value,
                        )
        stop_event = Event()
        app.state.scrape_stop_event = stop_event
        app.state.scrape_logger = logger
        worker = ensure_scheduler_started(stop_event, interval, logger) if interval > 0 else None
        if worker is None:
            logger.info("Scheduled notice polling disabled")
        if (
            settings.comparison_model == "semantic"
            and os.environ.get("FINALSAY_SKIP_WARMUP") != "1"
            and not os.environ.get("PYTEST_CURRENT_TEST")
        ):
            import threading

            def _warm_semantic() -> None:
                try:
                    from finalsay.models_iface.semantic_model import verify_semantic_runtime

                    if verify_semantic_runtime():
                        logger.info("Semantic ML models warmed up and runtime canary verified")
                    else:
                        logger.warning("Semantic ML warmup canary did not verify")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Semantic ML warmup failed: %s", type(exc).__name__)

            threading.Thread(target=_warm_semantic, name="finalsay-ml-warmup", daemon=True).start()
        try:
            yield
        finally:
            stop_event.set()
            if worker is not None:
                worker.join(timeout=2)

    docs_enabled = settings.environment != "production" or settings.debug
    app = FastAPI(
        title="FinalSay",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    @app.middleware("http")
    async def request_logging_middleware(request: Request, call_next):
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unhandled error processing %s %s: %s", request.method, request.url.path, exc)
            detail = (
                f"Server processing error: {str(exc)}"
                if settings.debug and settings.environment != "production"
                else "Internal server error"
            )
            response = JSONResponse(status_code=500, content={"detail": detail})
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if get_settings().environment == "production":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        elapsed_ms = (time.perf_counter() - start) * 1000
        logger.info(
            "%s %s -> %s (%.1fms)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        return response

    app.add_middleware(GZipMiddleware, minimum_size=500)

    # CORS for split deployment (e.g. Azure SWA frontend talking to ACA backend).
    # Auth rides in the Authorization header, not cookies, so credentialed requests
    # are never needed. Registered last so it wraps all responses, including 500s.
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    allow_origin_regex = (
        r"^https://.*\.azurestaticapps\.net$" if settings.environment != "production" else None
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_origin_regex=allow_origin_regex,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Create tables & run forward migrations once unless entrypoint already ran them under lock.
    if os.environ.get("FINALSAY_SKIP_STARTUP_MIGRATIONS") != "1":
        initialize_database(engine)

    from finalsay.db import SessionLocal
    from finalsay.auth import hash_password
    from finalsay.models import User, Institution
    with SessionLocal() as db:
        if settings.initial_admin_email and settings.initial_admin_password:
            from finalsay.services.provision_admin import create_first_admin
            try:
                create_first_admin(
                    db,
                    settings.initial_admin_email,
                    settings.initial_admin_password,
                    display_name="Administrator",
                )
                db.commit()
                logger.info("Provisioned initial administrator %s", settings.initial_admin_email)
            except ValueError as exc:
                db.rollback()
                logger.warning("Skipping initial admin provisioning: %s", exc)
            except IntegrityError:
                db.rollback()

        # Provision demo accounts only when explicitly opted in outside production.
        if settings.environment != "production" and settings.seed_demo_users:
            admin_email = "admin@finalsay.local"
            existing_admin = db.scalar(
                select(User).where(func.lower(User.email) == admin_email)
            )
            if existing_admin is None:
                try:
                    demo_admin = User(
                        email=admin_email,
                        hashed_password=hash_password("AdminPass12345678!"),
                        role="admin",
                        display_name="Administrator",
                    )
                    db.add(demo_admin)
                    db.commit()
                    logger.info("Provisioned demo admin %s", admin_email)
                except IntegrityError:
                    db.rollback()

            student_email = "student@finalsay.local"
            existing_student = db.scalar(
                select(User).where(func.lower(User.email) == student_email)
            )
            if existing_student is None:
                try:
                    first_inst = db.scalar(
                        select(Institution)
                        .where(Institution.active.is_(True))
                        .order_by(Institution.id)
                    )
                    demo_student = User(
                        email=student_email,
                        hashed_password=hash_password("Student123!"),
                        role="student",
                        display_name="Sample Student",
                        institution_id=first_inst.id if first_inst else None,
                    )
                    db.add(demo_student)
                    db.commit()
                    logger.info(
                        "Provisioned demo student %s (institution: %s)",
                        student_email,
                        first_inst.name if first_inst else None,
                    )
                except IntegrityError:
                    db.rollback()

    @app.get("/health", response_model=HealthResponse, tags=["health"])
    @app.get("/api/health", response_model=HealthResponse, tags=["health"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/api/health/ready", response_model=HealthResponse, tags=["health"])
    def health_ready(db: Session = Depends(get_db)) -> HealthResponse | JSONResponse:
        """Readiness probe: fails while the database is unreachable."""
        try:
            db.execute(text(
                "SELECT r.candidate_text_snapshot, r.candidate_sha256, r.extraction_sha256, "
                "r.detected_differences_json, s.last_success_at, a.bucket_key "
                "FROM relation_edge r, scrape_schedule_state s, auth_rate_limit_event a WHERE 1=0"
            ))
        except SQLAlchemyError as exc:
            logger.warning("Readiness check failed: %s", exc)
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        return HealthResponse(status="ok")

    @app.get("/api/health/ml", tags=["health"])
    def health_ml() -> dict[str, object]:
        """Report configured comparison model & whether semantic weights are warm/cached locally."""
        model_name = settings.comparison_model
        release_sha = os.environ.get("FINALSAY_RELEASE_SHA", "unknown")
        if model_name == "semantic":
            try:
                from finalsay.models_iface.semantic_model import semantic_model_status

                payload = semantic_model_status()
                payload["release_sha"] = release_sha
                return payload
            except Exception:  # noqa: BLE001
                return {
                    "schema_version": 2,
                    "status": "unavailable",
                    "model": "semantic",
                    "available": False,
                    "cached": False,
                    "loaded": False,
                    "embedding_cached": False,
                    "nli_cached": False,
                    "inference_verified": False,
                    "error_code": "model_probe_failed",
                    "detail": "Semantic model status unavailable.",
                    "release_sha": release_sha,
                }
        return {
            "schema_version": 2,
            "status": "ok",
            "model": model_name,
            "available": True,
            "cached": "not-applicable",
            "loaded": model_name == "mock",
            "inference_verified": False,
            "error_code": None,
            "detail": f"Configured model '{model_name}'.",
            "release_sha": release_sha,
        }

    @app.get("/api/health/details", tags=["health"])
    def health_details(
        request: Request,
        db: Session = Depends(get_db),
    ) -> dict[str, object]:
        """Service status across DB, ML, OCR, anchor, and scheduler (admin-gated in production)."""
        from finalsay.auth import get_current_user
        from finalsay.models import ApplicationSetting
        from finalsay.services.extraction import _tesseract_available
        from finalsay.services.scrape_runtime import is_scrape_running

        if get_settings().environment == "production" or os.getenv("CONTAINER_APP_NAME"):
            auth_header = request.headers.get("Authorization") or ""
            if not auth_header.lower().startswith("bearer "):
                raise HTTPException(
                    status_code=401,
                    detail="Authentication required for detailed diagnostics in production.",
                )
            token = auth_header.split(" ", 1)[1].strip()
            user = get_current_user(token=token, db=db)
            if user.role != "admin":
                raise HTTPException(
                    status_code=403,
                    detail="Administrator privileges required.",
                )

        db_ok = True
        try:
            db.execute(text("SELECT 1"))
        except SQLAlchemyError:
            db_ok = False

        effective_interval = settings.scrape_interval_seconds
        try:
            saved = db.get(ApplicationSetting, "scrape_interval_seconds")
            if saved is not None:
                effective_interval = int(saved.value)
        except (SQLAlchemyError, ValueError):
            pass

        ml_info = health_ml()
        email_configured = bool(
            settings.smtp_host
            and (settings.smtp_from or settings.smtp_user)
        )
        return {
            "status": "ok" if db_ok and ml_info.get("status") == "ok" else "degraded",
            "environment": settings.environment,
            "release_sha": os.environ.get("FINALSAY_RELEASE_SHA", "unknown"),
            "database": "ok" if db_ok else "unavailable",
            "ml": ml_info,
            "ocr_available": bool(_tesseract_available()),
            "anchor_mode": settings.anchor,
            "email_delivery_configured": email_configured,
            "email_delivery_status": "configured" if email_configured else "email delivery not configured",
            "scheduler_enabled": bool(settings.enable_background_scheduler and effective_interval > 0),
            "scheduler_interval_seconds": effective_interval,
            "scrape_running": is_scrape_running(),
        }

    app.include_router(auth_api.router)
    app.include_router(alerts_api.router)
    app.include_router(admin_notices_api.router)
    app.include_router(admin_users_api.router)
    app.include_router(benchmark_admin_api.router)
    app.include_router(provenance_api.router)
    app.include_router(comparison_api.router)
    app.include_router(ingestion_api.router)
    app.include_router(institutions_api.router)
    app.include_router(notices_api.router)
    app.include_router(reviewer_api.router)
    app.include_router(issuer_api.router)
    app.include_router(issuer_memberships_api.router)
    return app


app = create_app()

