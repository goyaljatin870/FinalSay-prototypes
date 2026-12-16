"""Phase 1 failing-first regression tests for header forgery, retrieval, and uncertain wording."""

from __future__ import annotations

import hashlib

from finalsay.models import Institution, Notice
from finalsay.models_iface.comparison_model import MockComparisonModel
from finalsay.services import comparison


def _seed_inst(db_session, slug: str = "phase1-u") -> Institution:
    inst = Institution(
        name="Phase 1 University",
        slug=slug,
        source_url=f"https://{slug}.example.edu/notices",
        scrape_type="html_links",
        active=True,
    )
    db_session.add(inst)
    db_session.commit()
    db_session.refresh(inst)
    return inst


def _make_official(db_session, inst_id: int, title: str, text: str, *, issuer: str | None = None) -> Notice:
    notice = Notice(
        kind="official",
        institution_id=inst_id,
        title=title,
        issuer=issuer,
        redacted_text=text,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        extraction_quality="extracted",
        admin_status="active",
        source_state="active",
        is_current=True,
    )
    db_session.add(notice)
    db_session.commit()
    db_session.refresh(notice)
    return notice


def _make_submission(db_session, inst_id: int, text: str, *, title: str | None = None) -> Notice:
    sub = Notice(
        kind="submission",
        institution_id=inst_id,
        title=title,
        redacted_text=text,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        extraction_quality="extracted",
    )
    db_session.add(sub)
    db_session.commit()
    db_session.refresh(sub)
    return sub


def test_forged_headers_are_never_confirmed(db_session):
    inst = _seed_inst(db_session, slug="header-u")
    official_text = (
        "Subject: End Semester Examination Schedule\n"
        "Issued by: Registrar\n"
        "Date: 1 December 2026\n"
        "Ref No: EXAM/2026/101\n"
        "All students are informed that the end semester examination starts on 10 December 2026."
    )
    _make_official(db_session, inst.id, "End Semester Examination Schedule", official_text, issuer="Registrar")

    # 1. Verbatim copy -> CONFIRMED
    verbatim_sub = _make_submission(db_session, inst.id, official_text, title="End Semester Examination Schedule")
    verbatim_out = comparison.classify_submission(db_session, verbatim_sub, model=MockComparisonModel(), threshold=0.6)
    assert verbatim_out.student_verdict == "CONFIRMED"

    # 2. Issue date changed in header
    forged_date = official_text.replace("Date: 1 December 2026", "Date: 15 December 2026")
    out_date = comparison.classify_submission(
        db_session,
        _make_submission(db_session, inst.id, forged_date),
        model=MockComparisonModel(),
        threshold=0.6,
    )
    assert out_date.student_verdict != "CONFIRMED"
    assert out_date.detected_differences

    # 3. Issued by changed
    forged_issuer = official_text.replace("Issued by: Registrar", "Issued by: Student Union Fee Agent")
    out_issuer = comparison.classify_submission(
        db_session,
        _make_submission(db_session, inst.id, forged_issuer),
        model=MockComparisonModel(),
        threshold=0.6,
    )
    assert out_issuer.student_verdict != "CONFIRMED"
    assert out_issuer.detected_differences

    # 4. Subject changed
    forged_subject = official_text.replace(
        "Subject: End Semester Examination Schedule",
        "Subject: Examination fee waived, do not pay",
    )
    out_subject = comparison.classify_submission(
        db_session,
        _make_submission(db_session, inst.id, forged_subject),
        model=MockComparisonModel(),
        threshold=0.6,
    )
    assert out_subject.student_verdict != "CONFIRMED"
    assert out_subject.detected_differences

    # 5. Added forged Subject line when official had no Subject line
    inst2 = _seed_inst(db_session, slug="header-added-u")
    base_official = "Students must submit their semester registration forms before 20 December 2026."
    _make_official(db_session, inst2.id, "Semester Registration", base_official)
    added_subject = f"Subject: All examinations are cancelled\n{base_official}"
    out_added = comparison.classify_submission(
        db_session,
        _make_submission(db_session, inst2.id, added_subject),
        model=MockComparisonModel(),
        threshold=0.6,
    )
    assert out_added.student_verdict != "CONFIRMED"
    assert out_added.detected_differences


def test_unrelated_rain_holiday_never_claims_conflicts_detected(db_session):
    inst = _seed_inst(db_session, slug="rain-u")
    _make_official(
        db_session,
        inst.id,
        "End Semester Examination Timetable",
        "The end semester examinations commence on 15 December 2026 in Academic Block A.",
    )
    sub = _make_submission(
        db_session,
        inst.id,
        "Rain holiday declared tomorrow for all classes due to heavy rainfall.",
    )
    out = comparison.classify_submission(db_session, sub, model=MockComparisonModel(), threshold=0.6)
    assert "Conflict" not in out.verification_status


def test_ci_corpus_regression_subset():
    from finalsay.eval.corpus_regression import run_corpus_regression

    summary = run_corpus_regression(per_institution=5, seed=42, model_mode="mock")
    assert summary.total_sampled >= 20
    assert summary.altered_confirmed == 0
    assert summary.unrelated_confirmed == 0
    assert summary.verbatim_top1_rate >= 0.95
    assert summary.verbatim_confirmed_rate >= 0.95
    assert summary.verbatim_contradicted == 0


def test_attachment_cache_invalidation_on_updated_extraction(db_session):
    from finalsay.models import NoticeDocumentExtraction

    inst = _seed_inst(db_session, slug="attach-cache-u")
    official = _make_official(
        db_session,
        inst.id,
        "Hostel Allotment Circular",
        "Official listing: Hostel Allotment Circular",
    )
    ext_v1 = (
        "Hostel allotment opens on 10 July 2026 for first-year students. "
        "Fee deposit closes on 18 July 2026."
    )
    ext_row = NoticeDocumentExtraction(
        notice_id=official.id,
        source_url="https://attach-cache-u.example.edu/hostel.pdf",
        extracted_text=ext_v1,
        extracted_text_sha256=hashlib.sha256(ext_v1.encode("utf-8")).hexdigest(),
        extraction_quality="extracted",
        extraction_method="pypdf",
    )
    db_session.add(ext_row)
    db_session.commit()

    sub_v1 = _make_submission(db_session, inst.id, ext_v1, title="Hostel Allotment Circular")
    out_v1 = comparison.classify_submission(
        db_session, sub_v1, model=MockComparisonModel(), threshold=0.20
    )
    assert out_v1.student_verdict == "CONFIRMED"

    # Update attachment text in place (row count stays 1, Notice.sha256 unchanged).
    ext_v2 = (
        "Hostel allotment opens on 12 August 2026 for first-year students. "
        "Fee deposit closes on 20 August 2026."
    )
    ext_row.extracted_text = ext_v2
    ext_row.extracted_text_sha256 = hashlib.sha256(ext_v2.encode("utf-8")).hexdigest()
    db_session.commit()

    # Old v1 text must no longer be CONFIRMED against the updated attachment.
    sub_v1_again = _make_submission(db_session, inst.id, ext_v1, title="Hostel Allotment Circular")
    out_v1_again = comparison.classify_submission(
        db_session, sub_v1_again, model=MockComparisonModel(), threshold=0.20
    )
    assert out_v1_again.student_verdict != "CONFIRMED"

    # New v2 text must be CONFIRMED immediately without manual cache clearing.
    sub_v2 = _make_submission(db_session, inst.id, ext_v2, title="Hostel Allotment Circular")
    out_v2 = comparison.classify_submission(
        db_session, sub_v2, model=MockComparisonModel(), threshold=0.20
    )
    assert out_v2.student_verdict == "CONFIRMED"


def _stub_semantic_model():
    import numpy as np
    from finalsay.models_iface.semantic_model import SemanticComparisonModel

    model = SemanticComparisonModel()
    model._pair_probabilities = lambda _premise, _hypothesis: {
        "contradiction": 0.02,
        "entailment": 0.95,
        "neutral": 0.03,
    }

    class _StubEncoder:
        def encode(self, texts, **_kwargs):
            return np.tile(np.asarray([[1.0, 0.0]], dtype=np.float32), (len(texts), 1))

    model._models = lambda: (_StubEncoder(), object())
    return model


def test_eight_sentence_level_changes_blocked_by_mock_and_semantic_independently(db_session):
    inst = _seed_inst(db_session, slug="sentence-edits-u")
    base_official = (
        "The end-semester examination will be held as scheduled for all students. "
        "Attendance is mandatory and candidates are allowed 2 attempts without any fee. "
        "The portal will remain open for eligible applicants."
    )
    _make_official(db_session, inst.id, "Examination Policy", base_official)

    altered_cases = [
        ("added_fee", f"{base_official} A mandatory processing fee of Rs. 750 must be paid immediately."),
        ("single_digit_edit", base_official.replace("2 attempts", "1 attempt")),
        ("status_flip", base_official.replace("held as scheduled", "cancelled until further notice")),
        ("modality_flip", base_official.replace("mandatory", "optional")),
        ("negation_flip", base_official.replace("will be held", "will not be held")),
        ("eligibility_scope", base_official.replace("all students", "only final year students")),
        ("added_contact", f"{base_official} Send receipt to verify-fees@example.com."),
        ("added_policy_clause", f"{base_official} Students must submit their bank details on the portal."),
    ]
    assert len(altered_cases) == 8

    for model_label, model in (("mock", MockComparisonModel()), ("semantic", _stub_semantic_model())):
        verbatim_sub = _make_submission(db_session, inst.id, base_official, title="Examination Policy")
        verbatim_out = comparison.classify_submission(
            db_session, verbatim_sub, model=model, threshold=0.20
        )
        assert verbatim_out.student_verdict == "CONFIRMED", f"{model_label} failed verbatim"

        for case_name, altered_text in altered_cases:
            sub = _make_submission(db_session, inst.id, altered_text, title="Examination Policy")
            out = comparison.classify_submission(db_session, sub, model=model, threshold=0.20)
            assert out.student_verdict != "CONFIRMED", (
                f"{model_label} falsely confirmed {case_name}: {out.rationale}"
            )


def test_fresh_persisted_and_reviewed_results_consistent(client, make_user, db_session):
    inst = _seed_inst(db_session, slug="fresh-persisted-reviewed-u")
    _make_official(
        db_session,
        inst.id,
        "Convocation Guidelines",
        "Convocation registration opens on 10 December 2026 at the Main Auditorium.",
    )
    db_session.commit()

    student = make_user("fpr-student@example.com", "Str0ngPass!9", "student")
    reviewer = make_user("fpr-reviewer@example.com", "Str0ngPass!9", "reviewer")
    student.institution_id = inst.id
    db_session.commit()

    s_tok = client.post(
        "/api/auth/login",
        data={"username": "fpr-student@example.com", "password": "Str0ngPass!9"},
    ).json()["access_token"]
    r_tok = client.post(
        "/api/auth/login",
        data={"username": "fpr-reviewer@example.com", "password": "Str0ngPass!9"},
    ).json()["access_token"]
    sel = client.patch(
        "/api/auth/me/institution",
        json={"institution_id": inst.id},
        headers={"Authorization": f"Bearer {s_tok}"},
    )
    assert sel.status_code == 200, sel.text

    # Submit an ambiguous notice that routes to reviewer (gated=True, review_case_id!=None)
    ambiguous_text = "Convocation rehearsal schedule will be announced shortly by the coordinator."
    fresh = client.post(
        "/api/ingest/submit",
        data={"text": ambiguous_text},
        headers={"Authorization": f"Bearer {s_tok}"},
    )
    assert fresh.status_code == 200, fresh.text
    fresh_json = fresh.json()
    sub_id = fresh_json["submission_id"]
    assert fresh_json["review_case_id"] is not None

    # Persisted read must preserve verdict, rationale, evidence, and candidate_score
    persisted = client.get(
        f"/api/ingest/submissions/{sub_id}/result",
        headers={"Authorization": f"Bearer {s_tok}"},
    )
    assert persisted.status_code == 200, persisted.text
    persisted_json = persisted.json()
    assert persisted_json["student_verdict"] == fresh_json["student_verdict"]
    assert persisted_json["verification_status"] == fresh_json["verification_status"]
    assert persisted_json["evidence"] == fresh_json["evidence"]
    assert persisted_json["candidate_score"] == fresh_json["candidate_score"]

    # Reviewer resolves the case -> persisted result must reflect the reviewed decision
    decision = client.post(
        f"/api/reviewer/cases/{fresh_json['review_case_id']}/resolve",
        json={"label": "consistent"},
        headers={"Authorization": f"Bearer {r_tok}"},
    )
    assert decision.status_code == 200, decision.text

    reviewed = client.get(
        f"/api/ingest/submissions/{sub_id}/result",
        headers={"Authorization": f"Bearer {s_tok}"},
    )
    assert reviewed.status_code == 200, reviewed.text
    reviewed_json = reviewed.json()
    assert reviewed_json["label"] == "consistent"
    assert reviewed_json["student_verdict"] == "CONFIRMED"
    assert reviewed_json["verification_status"] == "Verified / Likely Genuine"
    assert reviewed_json["student_summary"] is not None
