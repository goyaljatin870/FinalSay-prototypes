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
    assert any("fell back to mock" in f for f in failures)
    assert any("Unrelated notices confirmed" in f for f in failures)
