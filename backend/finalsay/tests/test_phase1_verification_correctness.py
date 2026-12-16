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
