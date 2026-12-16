"""Phase 10 hardening, structured factual diff, and bounded ML evaluation tests."""

from __future__ import annotations

import hashlib
import io

import pytest
from pypdf import PdfWriter

from finalsay.config import Settings
from finalsay.models import Institution, Notice
from finalsay.models_iface.comparison_model import MockComparisonModel
from finalsay.services import comparison
from finalsay.services.fact_diff import compare_structured_facts


def _auth_header(client, email: str, password: str) -> dict[str, str]:
    res = client.post(
        "/api/auth/login",
        data={"username": email, "password": password},
        headers={"Origin": "https://finalsay.example.edu"},
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _seed_institution(db_session, *, name: str = "Hardening U", slug: str = "hardening-u") -> Institution:
    inst = Institution(
        name=name,
        slug=slug,
        source_url=f"https://{slug}.example.edu/notices",
        scrape_type="html_links",
        active=True,
    )
    db_session.add(inst)
    db_session.commit()
    db_session.refresh(inst)
    return inst


def _make_official(db_session, institution_id: int, title: str, text: str) -> Notice:
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    notice = Notice(
        kind="official",
        institution_id=institution_id,
        title=title,
        redacted_text=text,
        sha256=sha,
        extraction_quality="extracted",
        admin_status="active",
        is_current=True,
    )
    db_session.add(notice)
    db_session.commit()
    db_session.refresh(notice)
    return notice


def test_structured_fact_diff_catches_dates_fees_times_and_status_flips():
    official = (
        "End Semester Examination Notice\n"
        "Ref No: EXAM/2026/104\n"
        "The examination will be held on 15 March 2026 at 10:00 AM in Room B-204.\n"
        "Examination fee is Rs. 500. Registration is open and attendance is mandatory."
    )

    altered_date = official.replace("15 March 2026", "18 March 2026")
    assert any(d.category == "dates" for d in compare_structured_facts(official, altered_date))

    altered_fee = official.replace("Rs. 500", "Rs. 5000")
    assert any(d.category == "fees" for d in compare_structured_facts(official, altered_fee))

    altered_time = official.replace("10:00 AM", "2:00 PM")
    assert any(d.category == "times" for d in compare_structured_facts(official, altered_time))

    altered_room = official.replace("Room B-204", "Room C-101")
    assert any(d.category == "venues" for d in compare_structured_facts(official, altered_room))

    altered_status = official.replace("Registration is open", "Registration is closed")
    assert any("status" in d.category or "registration" in d.category for d in compare_structured_facts(official, altered_status))

    altered_modality = official.replace("mandatory", "optional")
    assert any(d.category == "modality" for d in compare_structured_facts(official, altered_modality))


def test_verbatim_official_cancellation_notice_is_confirmed_not_falsely_contradicted(db_session):
    inst = _seed_institution(db_session, slug="cancel-u")
    official_text = (
        "Circular No: REG/2026/88\n"
        "The scheduled Mid-Semester Examination on 15 March 2026 stands cancelled due to administrative reasons."
    )
    _make_official(db_session, inst.id, "Mid-Semester Examination Cancellation", official_text)
    sub = Notice(
        kind="submission",
        institution_id=inst.id,
        title="Mid-Semester Examination Cancellation",
        redacted_text=official_text,
        sha256=hashlib.sha256(official_text.encode("utf-8")).hexdigest(),
        extraction_quality="extracted",
    )
    db_session.add(sub)
    db_session.commit()
    db_session.refresh(sub)

    outcome = comparison.classify_submission(db_session, sub, model=MockComparisonModel(), threshold=0.6)
    assert outcome.label == "consistent"
    assert outcome.student_verdict == "CONFIRMED"
    assert outcome.detected_differences == []


def test_mock_comparison_demonstration_benchmark_metrics():
    """Evaluate MockComparisonModel on a small labelled binary benchmark (consistent vs altered)."""
    model = MockComparisonModel()
    cases = [
        (
            "The examination will be held on 15 March 2026 at 10:00 AM. Fee is Rs. 500.",
            "The examination will be held on 15 March 2026 at 10:00 AM. Fee is Rs. 500.",
            "consistent",
        ),
        (
            "Hostel allotment starts on 10 July 2026 for first-year students.",
            "Hostel allotment starts on 10 July 2026 for first-year students.",
            "consistent",
        ),
        (
            "The examination will be held on 15 March 2026 at 10:00 AM.",
            "The examination will be held on 18 March 2026 at 10:00 AM.",
            "altered",
        ),
        (
            "Registration fee is Rs. 500 for all semester students.",
            "Registration fee is Rs. 5000 for all semester students.",
            "altered",
        ),
        (
            "Practical viva begins at 10:00 AM in Lab 3.",
            "Practical viva begins at 2:00 PM in Lab 3.",
            "altered",
        ),
        (
            "Online registration is open until 20 April 2026.",
            "Online registration is closed after 20 April 2026.",
            "altered",
        ),
        (
            "Attendance in the orientation session is mandatory for all freshers.",
            "Attendance in the orientation session is optional for all freshers.",
            "altered",
        ),
        (
            "The convocation rehearsal will be held in Auditorium A-1.",
            "The convocation rehearsal will be held in Auditorium B-4.",
            "altered",
        ),
    ]
    tp = fp = tn = fn = 0
    for premise, hypothesis, expected in cases:
        label, _conf, _rat = model.classify(premise, hypothesis)
        predicted_altered = label != "consistent"
        actual_altered = expected == "altered"
        if predicted_altered and actual_altered:
            tp += 1
        elif predicted_altered and not actual_altered:
            fp += 1
        elif not predicted_altered and not actual_altered:
            tn += 1
        else:
            fn += 1

    precision = tp / (tp + fp)
    recall = tp / (tp + fn)
    assert precision == 1.0
    assert recall == 1.0
    assert tn == 2 and fn == 0


def test_health_ml_and_details_endpoints(client):
    ml = client.get("/api/health/ml")
    assert ml.status_code == 200
    ml_data = ml.json()
    assert ("model" in ml_data) or ("embedding_model" in ml_data)

    details = client.get("/api/health/details")
    assert details.status_code == 200
    body = details.json()
    assert body["database"] == "ok"
    assert "ml" in body


def test_extract_preview_and_cron_wait_false(client, db_session):
    inst = _seed_institution(db_session, slug="preview-u")
    _make_official(db_session, inst.id, "Preview Notice", "Official exam date is 15 March 2026.")
    headers = _auth_header(client, "student@finalsay.local", "Student123!")

    # Create a tiny valid 1-page PDF with text? PyPDF blank page has no text, so test invalid image 422 cleanly.
    bad_img = client.post(
        "/api/ingest/extract-preview",
        files={"file": ("bad.png", b"NOT_A_PNG", "image/png")},
        headers={**headers, "Origin": "https://finalsay.example.edu"},
    )
    assert bad_img.status_code == 422

    # Test PDF blank/unreadable returns 422 cleanly.
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    blank_pdf = client.post(
        "/api/ingest/extract-preview",
        files={"file": ("blank.pdf", buf.getvalue(), "application/pdf")},
        headers={**headers, "Origin": "https://finalsay.example.edu"},
    )
    assert blank_pdf.status_code == 422

    # Admin activity & stats verdict counts
    admin_headers = _auth_header(client, "admin@finalsay.local", "AdminPass12345678!")
    stats = client.get("/api/admin/stats", headers=admin_headers)
    assert stats.status_code == 200
    assert "consistent_submissions" in stats.json()
    activity = client.get("/api/admin/activity", headers=admin_headers)
    assert activity.status_code == 200
    assert "recent_submissions" in activity.json()


def test_production_settings_rejects_localhost_public_url():
    with pytest.raises(ValueError, match="FINALSAY_PUBLIC_APP_URL"):
        Settings(
            environment="production",
            jwt_secret="s" * 40,
            database_url="postgresql+psycopg2://user:pass@pg.internal:5432/finalsay?sslmode=require",
            cors_origins="https://finalsay.example.edu",
            public_app_url="http://localhost:5173",
            comparison_model="semantic",
        )
