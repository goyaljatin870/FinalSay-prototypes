"""Isolated E2E backend server runner for Playwright tests."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_TMP_DIR = tempfile.mkdtemp(prefix="finalsay-e2e-", dir=_BACKEND_DIR)
_DB_PATH = os.path.join(_TMP_DIR, "e2e.db").replace("\\", "/")

os.environ["FINALSAY_DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
os.environ["FINALSAY_ENVIRONMENT"] = "development"
os.environ["FINALSAY_SEED_DEMO_USERS"] = "true"
os.environ["FINALSAY_COMPARISON_MODEL"] = "mock"
os.environ["FINALSAY_SCRAPE_INTERVAL_SECONDS"] = "0"
os.environ["FINALSAY_ENABLE_BACKGROUND_SCHEDULER"] = "false"
os.environ["FINALSAY_OFFLINE"] = "true"
os.environ["FINALSAY_ALLOW_OFFLINE_SOURCE_POLLING"] = "true"
os.environ["FINALSAY_RATE_LIMIT_ENABLED"] = "false"
os.environ["FINALSAY_JWT_SECRET"] = "e2e-test-secret-key-not-used-in-production"

atexit.register(lambda: shutil.rmtree(_TMP_DIR, ignore_errors=True))

import uvicorn  # noqa: E402
from finalsay.auth import hash_password  # noqa: E402
from finalsay.db import SessionLocal  # noqa: E402
from finalsay.main import app  # noqa: E402
from finalsay.models import Institution, IssuerMembership, Notice, User  # noqa: E402
from finalsay.services import ingestion, provenance  # noqa: E402


def _seed_e2e_corpus() -> None:
    with SessionLocal() as db:
        inst = db.query(Institution).filter(Institution.slug == "e2e-state-univ").one_or_none()
        if inst is None:
            inst = Institution(
                name="E2E State University",
                slug="e2e-state-univ",
                source_url="https://example.edu/notices",
                scrape_type="generic_html",
                scrape_enabled=False,
                active=True,
            )
            db.add(inst)
            db.flush()
        has_notice = (
            db.query(Notice)
            .filter(Notice.institution_id == inst.id, Notice.kind == "official")
            .first()
        )
        if has_notice is None:
            notice = ingestion.publish_official(
                db,
                text=(
                    "Issued by: Controller of Examinations\n"
                    "Subject: End Semester Examination Timetable\n"
                    "Attention: All undergraduate students\n"
                    "Notice Date: 10 Sept 2026\n"
                    "The end semester examinations begin on 15 Nov 2026.\n"
                    "Fee payment deadline: 30 Oct 2026."
                ),
                institution=inst,
                source_url="https://example.edu/notices/exam-timetable",
                source_key="e2e-exam-1",
                title="End Semester Examination Timetable",
                published_date="10 Sept 2026",
            )
            provenance.build_daily_merkle(db, notice.created_at.strftime("%Y-%m-%d"))

        reviewer = db.query(User).filter(User.email == "reviewer@e2e.local").one_or_none()
        if reviewer is None:
            db.add(
                User(
                    email="reviewer@e2e.local",
                    hashed_password=hash_password("ReviewerPass123!"),
                    role="reviewer",
                    display_name="E2E Reviewer",
                    active=True,
                )
            )
            db.flush()

        issuer = db.query(User).filter(User.email == "issuer@e2e.local").one_or_none()
        if issuer is None:
            issuer = User(
                email="issuer@e2e.local",
                hashed_password=hash_password("IssuerPass123!"),
                role="issuer",
                display_name="E2E Issuer",
                active=True,
            )
            db.add(issuer)
            db.flush()

        grant = (
            db.query(IssuerMembership)
            .filter(
                IssuerMembership.user_id == issuer.id,
                IssuerMembership.institution_id == inst.id,
            )
            .one_or_none()
        )
        if grant is None:
            db.add(IssuerMembership(user_id=issuer.id, institution_id=inst.id, active=True))

        sample_student = db.query(User).filter(User.email == "student@finalsay.local").one_or_none()
        if sample_student is not None and sample_student.institution_id is None:
            sample_student.institution_id = inst.id
        elif sample_student is None:
            db.add(
                User(
                    email="student@finalsay.local",
                    hashed_password=hash_password("Student123!"),
                    role="student",
                    display_name="Sample Student",
                    institution_id=inst.id,
                    active=True,
                )
            )
        db.commit()


if __name__ == "__main__":
    _seed_e2e_corpus()
    uvicorn.run(app, host="127.0.0.1", port=8100, log_level="warning")
