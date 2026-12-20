"""Unseen-topic invariants, immutable evidence snapshots, and eval gate checks."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from finalsay.api.ingestion import get_submission_result
from finalsay.db import Base
from finalsay.eval.corpus_regression import RegressionSummary, evaluate_gates
from finalsay.models import Institution, Notice, RelationEdge
from finalsay.models_iface.comparison_model import MockComparisonModel
from finalsay.services import comparison


LIBRARY_NOTICE = (
    "Subject: Central Library Extended Hours During Assessment Week\n"
    "Issued by: Chief Librarian\n"
    "Date: 18 November 2026\n"
    "Ref No: LIB/2026/088\n"
    "All hostel residents are informed that the reading room service opens on 20 November 2026. "
    "Library staff must scan every visitor card at the counter. "
    "Book returns must be completed by 05:00 PM at Hall 4. "
    "Reading room silence is mandatory for all residents."
)


def _setup_library_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    inst = Institution(
        name="North Campus Institute",
        slug="north-campus",
        source_url="https://example.edu/lib",
        scrape_type="html_links",
        active=True,
    )
    db.add(inst)
    db.flush()
    official = Notice(
        kind="official",
        institution_id=inst.id,
        title="Central Library Extended Hours During Assessment Week",
        issuer="Chief Librarian",
        published_date="18 November 2026",
        redacted_text=LIBRARY_NOTICE,
        sha256=hashlib.sha256(LIBRARY_NOTICE.encode("utf-8")).hexdigest(),
        extraction_quality="extracted",
        admin_status="active",
        source_state="active",
        is_current=True,
    )
    db.add(official)
    db.commit()
    return db, official


def test_unseen_topic_material_edits_and_equivalences():
    db, official = _setup_library_db()
    try:
        for src, dst in (
            ("All hostel residents", "Postgraduate residents"),
            ("Library staff must scan", "Students must scan"),
            ("by 05:00 PM", "after 05:00 PM"),
            ("service opens", "service closes"),
            ("20 November 2026.", "20 November 2026. Overnight fine doubles tomorrow."),
            ("Book returns must be completed by 05:00 PM at Hall 4. ", ""),
        ):
            text = LIBRARY_NOTICE.replace(src, dst)
            sub = Notice(
                kind="submission",
                institution_id=official.institution_id,
                redacted_text=text,
                sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                extraction_quality="extracted",
            )
            db.add(sub)
            db.commit()
            res = comparison.classify_submission(db, sub, model=MockComparisonModel(), threshold=0.20)
            assert res.student_verdict != "CONFIRMED", f"Expected non-CONFIRMED for {src}->{dst}"

        for src, dst in (
            ("by 05:00 PM", "no later than 05:00 PM"),
            ("All hostel residents are informed", "All hostel residents are hereby informed"),
        ):
            text = LIBRARY_NOTICE.replace(src, dst)
            sub = Notice(
                kind="submission",
                institution_id=official.institution_id,
                redacted_text=text,
                sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                extraction_quality="extracted",
            )
            db.add(sub)
            db.commit()
            res = comparison.classify_submission(db, sub, model=MockComparisonModel(), threshold=0.20)
            assert res.student_verdict != "CONTRADICTED", f"Equivalent phrasing flagged as CONTRADICTED: {src}->{dst}"
    finally:
        db.close()


def test_legacy_edge_with_detected_differences_cannot_reload_as_confirmed():
    db, official = _setup_library_db()
    try:
        altered = LIBRARY_NOTICE.replace("by 05:00 PM", "after 05:00 PM")
        sub = Notice(
            kind="submission",
            institution_id=official.institution_id,
            redacted_text=altered,
            sha256=hashlib.sha256(altered.encode("utf-8")).hexdigest(),
            extraction_quality="extracted",
        )
        db.add(sub)
        db.flush()
        legacy_edge = RelationEdge(
            src_notice_id=sub.id,
            dst_notice_id=official.id,
            label="consistent",
            confidence=0.95,
            rationale="Legacy edge",
            model="mock",
            status="auto",
            student_verdict="CONFIRMED",
            detected_differences_json=None,
        )
        db.add(legacy_edge)
        db.commit()

        report = get_submission_result(sub.id, db=db, current_user=SimpleNamespace(role="admin"))
        assert not (report.student_verdict == "CONFIRMED" and report.detected_differences)
        assert report.student_verdict == "NEEDS_MANUAL_VERIFICATION"
    finally:
        db.close()


def test_corpus_regression_gates_catch_empty_overlap_and_unrelated_confirmed():
    bad = RegressionSummary(
        model_mode="semantic",
        seed=42,
        split="holdout",
        group_count=0,
        group_overlap_count=2,
        empty_mutation_count=1,
        model_fallback_count=3,
        total_sampled=0,
        per_institution={},
        verbatim_total=0,
        verbatim_top1_hits=0,
        verbatim_top1_rate=0.0,
        verbatim_confirmed=0,
        verbatim_confirmed_rate=0.0,
        verbatim_contradicted=1,
        altered_total=0,
        altered_confirmed=1,
        altered_counts_by_type={},
        unrelated_total=5,
        unrelated_confirmed=1,
        elapsed_seconds=0.1,
    )
    failures = evaluate_gates(bad)
    assert any("verbatim_total" in f for f in failures)
    assert any("overlap" in f for f in failures)
    assert any("no-op" in f for f in failures)
    assert any("fell back or failed" in f for f in failures)
    assert any("Unrelated notices confirmed" in f for f in failures)


def test_time_normalization_ambiguity_and_invalid_values():
    from finalsay.services.fact_diff import extract_times

    assert extract_times("Submission deadline is noon.") == {"12:00"}
    assert extract_times("Submission deadline is 12:00 PM.") == {"12:00"}
    assert extract_times("Maintenance starts at midnight.") == {"00:00"}
    assert extract_times("Maintenance starts at 12:00 AM.") == {"00:00"}
    assert extract_times("Starts at 08:00 AM and returns at 06:00 PM.") == {"08:00", "18:00"}
    assert extract_times("Starts at 8:00 AM and returns at 18:00.") == {"08:00", "18:00"}
    # Bare 08:00 without meridiem stays ambiguous and never equals 08:00 AM.
    assert extract_times("Arrive by 08:00.") == {"ambig:08:00"}
    assert extract_times("Arrive by 08:00.") != extract_times("Arrive by 08:00 AM.")
    # Invalid clock values are never parsed as valid times.
    assert extract_times("Window closes at 25:00 or 13:00 PM or 09:75 AM.") == set()


def test_transfer_domains_and_generated_pdf_extraction():
    import fitz
    from finalsay.services.extraction import extract

    placement_notice = (
        "Subject: Campus Placement Drive Schedule\n"
        "Issued by: Placement Cell\n"
        "Date: 5 November 2026\n"
        "Ref No: PLC/2026/42\n"
        "All final year students must report to Auditorium A by 09:30 AM for company verification. "
        "Registration is free for all eligible candidates. Mobile phones are allowed in waiting Hall B."
    )
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), placement_notice)
    pdf_bytes = doc.tobytes()
    doc.close()

    extracted = extract(pdf_bytes=pdf_bytes)
    assert "Campus Placement Drive Schedule" in extracted.redacted_text

    db, official = _setup_library_db()
    try:
        official.title = "Campus Placement Drive Schedule"
        official.redacted_text = placement_notice
        official.sha256 = hashlib.sha256(placement_notice.encode("utf-8")).hexdigest()
        db.commit()

        exact_sub = Notice(
            kind="submission",
            institution_id=official.institution_id,
            redacted_text=extracted.redacted_text,
            sha256=hashlib.sha256(extracted.redacted_text.encode("utf-8")).hexdigest(),
            extraction_quality="extracted",
        )
        db.add(exact_sub)
        db.commit()
        assert comparison.classify_submission(db, exact_sub, model=MockComparisonModel(), threshold=0.20).student_verdict == "CONFIRMED"

        for src, dst in (
            ("free", "paid"),
            ("Mobile phones are allowed", "Mobile phones are banned"),
            ("Auditorium A", "Auditorium C"),
            ("09:30 AM", "after 09:30 AM"),
        ):
            altered = placement_notice.replace(src, dst)
            sub = Notice(
                kind="submission",
                institution_id=official.institution_id,
                redacted_text=altered,
                sha256=hashlib.sha256(altered.encode("utf-8")).hexdigest(),
                extraction_quality="extracted",
            )
            db.add(sub)
            db.commit()
            assert comparison.classify_submission(db, sub, model=MockComparisonModel(), threshold=0.20).student_verdict != "CONFIRMED"
    finally:
        db.close()


def test_historical_evidence_status_changed_unavailable_and_legacy_unknown():
    db, official = _setup_library_db()
    try:
        sub = Notice(
            kind="submission",
            institution_id=official.institution_id,
            redacted_text=LIBRARY_NOTICE,
            sha256=official.sha256,
            extraction_quality="extracted",
        )
        db.add(sub)
        db.commit()
        out = comparison.classify_submission(db, sub, model=MockComparisonModel(), threshold=0.20)
        assert out.student_verdict == "CONFIRMED"

        # Modify official notice body in-place after verification
        official.redacted_text = LIBRARY_NOTICE.replace("Hall 4", "Hall 9")
        official.sha256 = hashlib.sha256(official.redacted_text.encode("utf-8")).hexdigest()
        db.commit()
        changed_report = get_submission_result(sub.id, db=db, current_user=SimpleNamespace(role="admin"))
        assert changed_report.evidence_status == "changed"
        assert changed_report.evidence_changed_reason
        assert changed_report.historical_official_text and "Hall 4" in changed_report.historical_official_text

        # Moderated / removed official notice marks evidence unavailable
        official.source_state = "removed"
        db.commit()
        unavail_report = get_submission_result(sub.id, db=db, current_user=SimpleNamespace(role="admin"))
        assert unavail_report.evidence_status == "unavailable"

        # Legacy edge lacking hashes marks evidence unknown
        out.edge.candidate_sha256 = None
        out.edge.extraction_sha256 = None
        official.source_state = "active"
        db.commit()
        legacy_report = get_submission_result(sub.id, db=db, current_user=SimpleNamespace(role="admin"))
        assert legacy_report.evidence_status == "unknown"
    finally:
        db.close()


def test_semantic_integrity_ranking_only_nli_only_and_zero_predictions(monkeypatch):
    from finalsay.eval import corpus_regression as bench
    from finalsay.models_iface.semantic_model import SemanticComparisonModel, SemanticModelUnavailable

    monkeypatch.setattr(SemanticComparisonModel, "embed", lambda *_a, **_kw: __import__("numpy").ones((1, 4)))
    monkeypatch.setattr(
        SemanticComparisonModel,
        "classify_with_evidence",
        lambda *_a, **_kw: ("contradictory", 0.9, "Differs", ["NLI contradiction"]),
    )

    # 1. Ranking-only outage still fails strict semantic gate
    def fail_rank(*_a, **_kw):
        raise SemanticModelUnavailable("Ranking unavailable")

    monkeypatch.setattr(SemanticComparisonModel, "rank_candidates", fail_rank)
    s_rank = bench.run_corpus_regression(per_institution=1, seed=42, model_mode="semantic")
    assert s_rank.model_fallback_count > 0
    assert bench.evaluate_gates(s_rank)

    # 2. All-shortcut zero-classification summary fails strict gate
    zero_nli = RegressionSummary(
        model_mode="semantic",
        seed=42,
        split="holdout",
        group_count=4,
        group_overlap_count=0,
        empty_mutation_count=0,
        model_fallback_count=0,
        total_sampled=4,
        per_institution={"u": 4},
        verbatim_total=4,
        verbatim_top1_hits=4,
        verbatim_top1_rate=1.0,
        verbatim_confirmed=4,
        verbatim_confirmed_rate=1.0,
        verbatim_contradicted=0,
        altered_total=4,
        altered_confirmed=0,
        altered_counts_by_type={},
        unrelated_total=0,
        unrelated_confirmed=0,
        elapsed_seconds=0.1,
        semantic_preflight_ok=True,
        semantic_classification_successes=0,
    )
    assert any("zero genuine NLI" in f for f in evaluate_gates(zero_nli))

def test_versioned_semantic_engine_tracks_actual_classification(monkeypatch):
    from finalsay.models_iface.semantic_model import SemanticComparisonModel

    model = SemanticComparisonModel()
    monkeypatch.setattr(model, "rank_candidates", lambda sub, rows: [(row, .99, .99) for row in rows])
    monkeypatch.setattr(model, "classify_with_evidence", lambda *args: ("contradictory", .95, "Test", []))
    db, official = _setup_library_db()
    try:
        for exact in (True, False):
            text = LIBRARY_NOTICE if exact else LIBRARY_NOTICE.replace("05:00 PM", "06:00 PM")
            sub = Notice(kind="submission", institution_id=official.institution_id,
                         redacted_text=text, sha256=hashlib.sha256(text.encode()).hexdigest(),
                         extraction_quality="extracted")
            db.add(sub)
            db.commit()
            out = comparison.classify_submission(db, sub, model=model, threshold=.20)
            assert out.model_requested == "semantic"
            assert out.semantic_ranking_succeeded
            assert out.model_used == ("exact-match" if exact else model.name)
            assert out.semantic_classification_succeeded is (None if exact else True)
    finally:
        db.close()
