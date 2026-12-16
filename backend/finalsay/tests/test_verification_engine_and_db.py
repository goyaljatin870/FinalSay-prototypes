"""Phase 2 verification engine, database consistency, and full API regression tests."""

from __future__ import annotations

from datetime import datetime, timezone
import io

from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from finalsay.models import (
    Institution,
    Notice,
    NoticeField,
    NoticeFollow,
    RelationEdge,
    StudentNotification,
    User,
)
from finalsay.models_iface.comparison_model import MockComparisonModel
from finalsay.services import comparison, extraction, ingestion


def _auth_header(client, email: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", data={"username": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _seed_institution(db_session, *, name="Test Institute", slug="test-inst") -> Institution:
    inst = db_session.scalar(select(Institution).where(Institution.slug == slug))
    if inst is None:
        inst = Institution(name=name, slug=slug, scrape_type="thapar_html", active=True)
        db_session.add(inst)
        db_session.commit()
        db_session.refresh(inst)
    return inst


def _make_notice(
    db_session,
    *,
    kind: str,
    text: str,
    title: str,
    institution_id: int,
    extraction_quality: str = "extracted",
    source_url: str | None = None,
    submitted_by: int | None = None,
) -> Notice:
    notice = Notice(
        institution_id=institution_id,
        kind=kind,
        title=title,
        redacted_text=text,
        extraction_quality=extraction_quality,
        source_url=source_url,
        submitted_by=submitted_by,
        created_at=datetime.now(timezone.utc),
    )
    db_session.add(notice)
    db_session.flush()
    fields = extraction.extract_fields(text)
    for field_name, (value, conf) in fields.items():
        if value is not None:
            db_session.add(
                NoticeField(
                    notice_id=notice.id,
                    field_name=field_name,
                    value=value,
                    confidence=conf,
                )
            )
    db_session.commit()
    db_session.refresh(notice)
    return notice


def test_reference_number_extraction_and_mismatch_flags_suspicious(db_session):
    fields = extraction.extract_fields(
        "Ref No: REG/2026/104\nDated: 14 November 2026\nEnd semester exams begin 10 December 2026."
    )
    assert fields["reference_no"][0] is not None
    assert "REG/2026/104" in fields["reference_no"][0]

    # Non-alphanumeric words after "Reference" must not pollute reference_no.
    assert extraction.extract_fields("Notice for general reference only.")["reference_no"][0] is None

    inst = _seed_institution(db_session)
    _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="End Semester Examination Schedule",
        source_url="https://university.edu/notices/exams-2026.pdf",
        text=(
            "Issued by: Controller of Examinations\n"
            "Ref No: REG/2026/104\n"
            "Dated: 14 November 2026\n"
            "The end semester examinations begin on 10 December 2026."
        ),
    )
    altered_ref_sub = _make_notice(
        db_session,
        kind="submission",
        institution_id=inst.id,
        title="End Semester Examination Schedule",
        text=(
            "Issued by: Controller of Examinations\n"
            "Ref No: REG/2026/999\n"
            "Dated: 14 November 2026\n"
            "The end semester examinations begin on 10 December 2026."
        ),
    )
    outcome = comparison.classify_submission(
        db_session, altered_ref_sub, model=MockComparisonModel()
    )
    assert outcome.student_verdict == "CONTRADICTED"
    assert outcome.authenticity_tier == "Suspicious"
    assert outcome.verification_status == "Suspicious / Conflicts Detected"
    assert any("reference number mismatch" in item.lower() for item in outcome.suspicious_signals)


def test_signature_or_seal_never_proves_authenticity_without_authoritative_match(db_session):
    inst = _seed_institution(db_session, name="Signature Test University", slug="sig-test-u")
    unmatched_with_seal = _make_notice(
        db_session,
        kind="submission",
        institution_id=inst.id,
        title="Hostel Fee Waiver Order",
        text=(
            "Office of the Registrar\n"
            "Ref No: REG/FEE/2026/77\n"
            "All students are exempted from hostel fees.\n"
            "Sd/- Controller of Examinations\n"
            "[Official Seal]"
        ),
    )
    outcome = comparison.classify_submission(
        db_session, unmatched_with_seal, model=MockComparisonModel()
    )
    assert outcome.student_verdict == "NOT_FOUND"
    assert outcome.authenticity_tier == "Unverified"
    assert outcome.verification_status == "Unverified / Insufficient Information"
    assert any("signature" in item.lower() for item in outcome.missing_elements)


def test_phishing_shortlink_and_upi_cues_mark_suspicious_even_without_official_match(db_session):
    inst = _seed_institution(db_session, name="Phishing Check Inst", slug="phish-inst")
    _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="Urgent Fee Deposit Window",
        source_url="https://university.edu/notices/fee-window",
        text=(
            "Issued by: Finance Office\n"
            "Ref No: FIN/2026/09\n"
            "Tuition fee window closes on 25 November 2026 via the official student portal."
        ),
    )
    phishing_sub = _make_notice(
        db_session,
        kind="submission",
        institution_id=inst.id,
        title="Urgent Fee Deposit Window",
        text=(
            "Issued by: Finance Office\n"
            "Ref No: FIN/2026/09\n"
            "Pay fee immediately via UPI: hosteladmin@paytm or open https://bit.ly/pay-hostel-now\n"
            "Sd/- Authorized Signatory"
        ),
    )
    outcome = comparison.classify_submission(
        db_session, phishing_sub, model=MockComparisonModel()
    )
    assert outcome.authenticity_tier == "Suspicious"
    assert outcome.verification_status == "Requires Manual Verification (Suspicious Cues)"
    assert any("shortened" in item.lower() or "upi" in item.lower() for item in outcome.suspicious_signals)


def test_authenticity_tier_distinguishes_authoritative_vs_unconfirmed_vs_unverified(db_session):
    inst = _seed_institution(db_session, name="Tier Matrix Inst", slug="tier-matrix")
    authoritative_official = _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="Library Extended Hours Circular",
        source_url="https://university.edu/library-hours.pdf",
        extraction_quality="extracted",
        text=(
            "Ref No: LIB/2026/03\n"
            "The central library will remain open until 11:00 PM on working days."
        ),
    )
    confirmed_sub = _make_notice(
        db_session,
        kind="submission",
        institution_id=inst.id,
        title="Library Extended Hours Circular",
        text=(
            "Ref No: LIB/2026/03\n"
            "The central library will remain open until 11:00 PM on working days."
        ),
    )
    confirmed_outcome = comparison.classify_submission(
        db_session, confirmed_sub, model=MockComparisonModel()
    )
    assert confirmed_outcome.student_verdict == "CONFIRMED"
    assert confirmed_outcome.authenticity_tier == "Verified against an authoritative source"
    assert authoritative_official.id == confirmed_outcome.candidate.id

    # When only confirmed via synthetic/non-HTTPS unverified metadata ("unconfirmed" provenance):
    synthetic_official = _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="Local Draft Notice",
        source_url=None,
        extraction_quality="synthetic_fixture",
        text="Internal workshop starts at 10 AM.",
    )
    # Direct audit check confirms non-authoritative source cannot claim authoritative verification:
    status_text, tier, suspicious, _missing, _dup = comparison.verification_audit_for(
        db_session,
        confirmed_sub,
        synthetic_official,
        label="consistent",
        rationale="Consistent",
        student_verdict="CONFIRMED",
    )
    assert status_text == "Verified / Likely Genuine"
    assert tier == "Likely genuine but not independently confirmed"
    assert not suspicious


def test_submit_rollback_leaves_no_orphaned_notice_when_comparison_fails(
    client, db_session, monkeypatch
):
    inst = _seed_institution(db_session, name="Rollback U", slug="rollback-u")
    _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="Existing Notice",
        text="Official calendar notice dated 10 November 2026.",
    )
    headers = _auth_header(client, "student@finalsay.local", "Student123!")
    assert (
        client.patch(
            "/api/auth/me/institution",
            json={"institution_id": inst.id},
            headers=headers,
        ).status_code
        == 200
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("Simulated comparison crash")

    monkeypatch.setattr(comparison, "classify_submission", _boom)

    before_count = db_session.query(Notice).filter(Notice.kind == "submission").count()
    res = client.post(
        "/api/ingest/submit",
        data={"institution_id": str(inst.id), "text": "Notice awaiting rollback."},
        headers={**headers, "Origin": "https://finalsay.example.edu"},
    )
    assert res.status_code == 500
    assert res.json()["detail"] == "Internal server error"
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert "access-control-allow-origin" in res.headers
    db_session.expire_all()
    after_count = db_session.query(Notice).filter(Notice.kind == "submission").count()
    assert after_count == before_count


def test_admin_notice_revise_rollback_preserves_original_content(client, db_session, monkeypatch):
    inst = _seed_institution(db_session, name="Revise Rollback U", slug="revise-rb")
    official = _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="Original Exam Date",
        text="Exams start 1 December 2026.",
    )
    headers = _auth_header(client, "admin@finalsay.local", "AdminPass12345678!")

    from finalsay.services import provenance

    def _merkle_boom(*_args, **_kwargs):
        raise RuntimeError("Simulated merkle failure")

    monkeypatch.setattr(provenance, "build_daily_merkle", _merkle_boom)

    res = client.put(
        f"/api/admin/notices/{official.id}/content",
        json={"title": "Corrupted Title", "text": "Tampered body text"},
        headers=headers,
    )
    assert res.status_code == 500
    assert res.json()["detail"] == "Internal server error"

    db_session.expire_all()
    unchanged = db_session.get(Notice, official.id)
    assert unchanged is not None
    assert unchanged.title == "Original Exam Date"


def test_database_unique_constraints_and_delete_cleanup(client, db_session):
    inst = _seed_institution(db_session, name="Cascade U", slug="cascade-u")
    admin_headers = _auth_header(client, "admin@finalsay.local", "AdminPass12345678!")
    student_headers = _auth_header(client, "student@finalsay.local", "Student123!")

    student = db_session.scalar(select(User).where(User.email == "student@finalsay.local"))
    assert student is not None
    notice = _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="Cascade Cleanup Notice",
        text="Exam date is 18 December 2026.",
    )

    # DB enforces unique (user_id, notice_id) follow pair.
    db_session.add(NoticeFollow(user_id=student.id, notice_id=notice.id))
    db_session.commit()
    db_session.add(NoticeFollow(user_id=student.id, notice_id=notice.id))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    notif = StudentNotification(
        user_id=student.id,
        notice_id=notice.id,
        title="Notice update",
        message="Date updated",
        kind="revised",
        dedupe_key=f"test-notif-{notice.id}",
    )
    db_session.add(notif)
    db_session.commit()

    # Student follows and reads notification via API before admin removes notice.
    assert client.get("/api/alerts/follows", headers=student_headers).status_code == 200
    assert client.get("/api/alerts/unread-count", headers=student_headers).json()["unread_count"] >= 1

    # Deleting the notice via admin API succeeds cleanly without FK IntegrityError.
    notice_id = notice.id
    del_res = client.delete(f"/api/admin/notices/{notice_id}", headers=admin_headers)
    assert del_res.status_code == 200
    assert del_res.json()["status"] == "deleted"

    db_session.expire_all()
    assert db_session.get(Notice, notice_id) is None
    assert db_session.scalar(select(NoticeFollow).where(NoticeFollow.notice_id == notice_id)) is None


def test_valid_png_upload_and_alerts_schedule_provenance_endpoints(client, db_session):
    inst = _seed_institution(db_session, name="API Surface U", slug="api-surface-u")
    admin_headers = _auth_header(client, "admin@finalsay.local", "AdminPass12345678!")
    student_headers = _auth_header(client, "student@finalsay.local", "Student123!")
    assert (
        client.patch(
            "/api/auth/me/institution",
            json={"institution_id": inst.id},
            headers=student_headers,
        ).status_code
        == 200
    )

    # Valid PNG upload (gracefully returns 200 if OCR works, or 422 with structured detail if tesseract missing).
    buf = io.BytesIO()
    Image.new("RGB", (60, 20), color=(255, 255, 255)).save(buf, format="PNG")
    img_res = client.post(
        "/api/ingest/submit",
        data={"institution_id": str(inst.id), "text": ""},
        files={"file": ("notice.png", buf.getvalue(), "image/png")},
        headers=student_headers,
    )
    assert img_res.status_code in (200, 422)
    if img_res.status_code == 422:
        assert "detail" in img_res.json()

    # Source lifecycle: duplicate slug returns 409; update + delete works; student gets 403.
    create_src = client.post(
        "/api/ingest/sources",
        json={
            "name": "Extra College",
            "slug": "extra-college",
            "scrape_type": "generic_html",
            "source_url": "https://example.edu/notices",
        },
        headers=admin_headers,
    )
    assert create_src.status_code == 201
    src_id = create_src.json()["id"]

    dup_src = client.post(
        "/api/ingest/sources",
        json={
            "name": "Extra College 2",
            "slug": "extra-college",
            "scrape_type": "generic_html",
            "source_url": "https://example.edu/notices",
        },
        headers=admin_headers,
    )
    assert dup_src.status_code == 409

    assert (
        client.put(
            f"/api/ingest/sources/{src_id}",
            json={"active": False, "scrape_enabled": False},
            headers=admin_headers,
        ).status_code
        == 200
    )
    assert client.delete(f"/api/ingest/sources/{src_id}", headers=admin_headers).status_code == 200
    assert (
        client.post(
            "/api/ingest/sources",
            json={
                "name": "Student Forbidden",
                "slug": "student-forbidden",
                "scrape_type": "generic_html",
                "source_url": "https://example.edu/notices",
            },
            headers=student_headers,
        ).status_code
        == 403
    )
    assert client.get("/api/ingest/runs", headers=student_headers).status_code == 403

    # Schedule & runs
    sched = client.get("/api/ingest/schedule", headers=admin_headers)
    assert sched.status_code == 200
    assert (
        client.put(
            "/api/ingest/schedule",
            json={"interval_seconds": 300},
            headers=admin_headers,
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/api/ingest/schedule",
            json={"interval_seconds": 1800},
            headers=admin_headers,
        ).status_code
        == 200
    )
    assert client.get("/api/ingest/runs", headers=admin_headers).status_code == 200

    # Student topic & notice alerts flow
    assert (
        client.patch(
            "/api/auth/me/institution",
            json={"institution_id": inst.id},
            headers=student_headers,
        ).status_code
        == 200
    )
    official = _make_notice(
        db_session,
        kind="official",
        institution_id=inst.id,
        title="Scholarship Renewal Circular",
        text="Scholarship forms close on 30 November 2026.",
    )
    assert (
        client.post(f"/api/alerts/notices/{official.id}/follow", headers=student_headers).status_code
        in (200, 201)
    )
    cat_res = client.post(
        "/api/alerts/categories",
        json={"category_label": "scholarship"},
        headers=student_headers,
    )
    assert cat_res.status_code in (200, 201)
    cat_id = cat_res.json()["id"]
    assert (
        client.delete(f"/api/alerts/categories/{cat_id}", headers=student_headers).status_code
        == 200
    )
    assert (
        client.delete(f"/api/alerts/notices/{official.id}/follow", headers=student_headers).status_code
        == 200
    )
    assert client.patch("/api/alerts/read-all", headers=student_headers).status_code == 200

    # Notice versions & provenance endpoints
    assert client.get(f"/api/notices/{official.id}/versions", headers=student_headers).status_code == 200
    assert client.get("/api/notices/999999", headers=student_headers).status_code == 404
    prov_build = client.post("/api/provenance/build", headers=admin_headers)
    assert prov_build.status_code in (200, 201)
    assert client.get(f"/api/provenance/verify/{official.id}").status_code == 401
    assert (
        client.get(f"/api/provenance/verify/{official.id}", headers=student_headers).status_code
        == 200
    )
