"""Run from backend with python -m pytest -q -s finalsay/tests/test_finalsay_recheck.py.
Uses synthetic notices, in-memory SQLite and the local mock engine only.
"""
import hashlib

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from finalsay.db import Base
from finalsay.models import Institution, Notice
from finalsay.models_iface.comparison_model import MockComparisonModel
from finalsay.services import comparison, retrieval_index


TITLE = "End Semester Examination Schedule"
OFFICIAL = """Subject: End Semester Examination Schedule
Issued by: Registrar
Date: 1 December 2026
Ref No: EXAM/2026/101
All students are informed that the end semester examination starts on 10 December 2026. Students must bring a printed admit card. Attendance is mandatory for all students. The examination will be held in Room 102. Students must arrive by 09:00 AM."""


@pytest.fixture
def corpus():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            inst = Institution(name="Example University", slug="example-u",
                               source_url="https://example.edu/notices",
                               scrape_type="html_links", active=True)
            db.add(inst)
            db.flush()
            item = Notice(kind="official", institution_id=inst.id, title=TITLE,
                          issuer="Registrar", redacted_text=OFFICIAL,
                          sha256=hashlib.sha256(OFFICIAL.encode()).hexdigest(),
                          extraction_quality="extracted", admin_status="active",
                          source_state="active", is_current=True)
            db.add(item)
            db.commit()
            yield db, item
    finally:
        engine.dispose()


@pytest.mark.parametrize("before,after", [
    ("All students", "All students"),
    ("10 December", "11 December"),
    ("09:00 AM", "11:00 AM"),
    ("Room 102", "Room 305"),
    ("mandatory for all students", "mandatory for first-year students only"),
    ("a printed admit card", "a digital admit card"),
    ("a printed admit card", "a student ID instead of an admit card"),
    ("a printed admit card", "a handwritten permission slip"),
    ("Room 102", "Room 102, North Campus"),
    ("by 09:00 AM", "after 09:00 AM"),
    ("All students", "Only final-year students"),
    ("a printed admit card", "a printed admit card and a medical certificate"),
], ids=["original","date","clock","room","attendance_scope","digital_card",
        "id_substitution","permission_slip","campus","arrival_rule","audience","extra_document"])
def test_material_changes(corpus, before, after):
    db, item = corpus
    assert OFFICIAL.count(before) == 1
    body = OFFICIAL.replace(before, after)
    sub = Notice(kind="submission", institution_id=item.institution_id,
                 redacted_text=body, sha256=hashlib.sha256(body.encode()).hexdigest(),
                 extraction_quality="extracted")
    db.add(sub)
    db.commit()
    result = comparison.classify_submission(db, sub, model=MockComparisonModel(), threshold=0.20)
    print(after, result.student_verdict, result.confidence, result.authenticity_tier)
    if before == after:
        assert result.student_verdict == "CONFIRMED"
    else:
        assert result.student_verdict != "CONFIRMED"


def test_updated_attachment_replaces_old_match(corpus):
    _, item = corpus
    first = retrieval_index.get_institution_index(item.institution_id, [item], {item.id: ["Old attachment details"]})
    assert first.query("Old attachment details")[0] == item.id
    second = retrieval_index.get_institution_index(item.institution_id, [item], {item.id: ["New attachment details"]})
    assert second.query("New attachment details")[0] == item.id
    assert second.query("Old attachment details")[0] is None


def test_scheduled_success_records_freshness(corpus, monkeypatch):
    import logging
    from finalsay.models import ScrapeScheduleState
    from finalsay.services import scrape_runtime as rt
    db, _ = corpus
    monkeypatch.setattr(rt, "SessionLocal", lambda: Session(db.get_bind()))
    monkeypatch.setattr(rt, "acquire_scrape_slot", lambda: True)
    monkeypatch.setattr(rt, "release_scrape_slot", lambda: None)
    monkeypatch.setattr(rt, "_configured_interval_seconds", lambda interval: interval)
    monkeypatch.setattr(rt, "fetch_all", lambda *args, **kwargs: {
        "created": 1, "modified": 0, "skipped": 0, "errors": 0,
        "institutions": [{"slug": "example-u", "error": None}]})
    monkeypatch.setattr(rt, "_run_document_extraction_refresh",
                        lambda *args: {"stored": 1, "errors": []})
    result = rt.run_scheduled_poll_cycle(3600, logging.getLogger("audit"), force=True)
    assert result["status"] == "ok"
    db.expire_all()
    state = db.get(ScrapeScheduleState, 1)
    assert state.last_completed_at is not None
    assert state.last_success_at is not None
    assert state.last_success_at >= state.last_attempted_at
