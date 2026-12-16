"""Additional mock verification checks for FinalSay 0eb2b9e.
Run from backend using python -m pytest -v <path to this file>.
No live services. Reuses the project's isolated official notice fixture.
The omission tests assume the text is presented as a full notice.
"""
import hashlib

import pytest
from finalsay.tests.test_finalsay_recheck import corpus, OFFICIAL
from finalsay.services import comparison
from finalsay.models import Notice
from finalsay.models_iface.comparison_model import MockComparisonModel


MATERIAL = [
    ("All students", "Postgraduate students"),
    ("All students", "International students"),
    ("mandatory for all students", "mandatory for postgraduate students"),
    ("Room 102", "Room 102 in Building B"),
    ("by 09:00 AM", "at or after 09:00 AM"),
    ("by 09:00 AM", "starting at 09:00 AM"),
    ("a printed admit card", "a printed admit card or passport"),
    ("Students must bring", "Invigilators must bring"),
    ("examination starts", "examination ends"),
    ("Room 102", "Room 102B"),
    ("10 December 2026.", "10 December 2026. Registration closes tomorrow."),
]
OMISSIONS = [
    ("Students must bring a printed admit card. ", ""),
    ("Attendance is mandatory for all students. ", ""),
    ("Students must arrive by 09:00 AM.", ""),
]
EQUIVALENT = [
    ("by 09:00 AM", "no later than 09:00 AM"),
    ("a printed admit card", "a hard copy of the admit card"),
    ("must bring", "need to bring"),
    ("All students are informed", "All students are hereby informed"),
]


def assess(corpus, src, dst):
    db, official = corpus
    assert OFFICIAL.count(src) == 1
    body = OFFICIAL.replace(src, dst)
    sub = Notice(kind="submission", institution_id=official.institution_id,
                 redacted_text=body, sha256=hashlib.sha256(body.encode()).hexdigest(),
                 extraction_quality="extracted")
    db.add(sub)
    db.commit()
    result = comparison.classify_submission(db, sub, model=MockComparisonModel(), threshold=0.20)
    print(src, "=>", dst, result.student_verdict, result.authenticity_tier)
    return result


@pytest.mark.parametrize("src,dst", MATERIAL)
def test_material_edit_needs_evidence(corpus, src, dst):
    result = assess(corpus, src, dst)
    assert result.student_verdict != "CONFIRMED"


@pytest.mark.parametrize("src,dst", OMISSIONS)
def test_full_notice_missing_instruction(corpus, src, dst):
    result = assess(corpus, src, dst)
    assert result.student_verdict != "CONFIRMED", "Distinguish an excerpt from a complete confirmed notice"


@pytest.mark.parametrize("src,dst", EQUIVALENT)
def test_equivalent_wording_is_not_a_conflict(corpus, src, dst):
    result = assess(corpus, src, dst)
    assert result.student_verdict != "CONTRADICTED"


def test_title_only_index_change(corpus):
    from finalsay.services.retrieval_index import get_institution_index
    _, item = corpus
    item.title = "Botany scholarship"
    old = get_institution_index(item.institution_id, [item], {})
    assert old.query("botany")[1].get(item.id, 0) > 0
    item.title = "Zoology scholarship"
    current = get_institution_index(item.institution_id, [item], {})
    assert current.query("zoology")[1].get(item.id, 0) > 0


def test_replaced_evidence_is_not_silently_attributed_to_prior_verdict(corpus):
    from finalsay.models import NoticeDocumentExtraction
    from finalsay.api.ingestion import get_submission_result
    from types import SimpleNamespace
    db, item = corpus
    original = OFFICIAL + " Hall tickets are available at the office."
    digest = hashlib.sha256(original.encode()).hexdigest()
    extraction = NoticeDocumentExtraction(
        notice_id=item.id, source_url="https://example.edu/exam.pdf",
        extracted_text=original, extracted_text_sha256=digest,
        extraction_quality="extracted", extraction_method="pypdf")
    sub = Notice(kind="submission", institution_id=item.institution_id,
                 redacted_text=original, sha256=digest, extraction_quality="extracted")
    db.add_all([extraction, sub])
    db.commit()
    result = comparison.classify_submission(db, sub, model=MockComparisonModel(), threshold=.20)
    assert result.student_verdict == "CONFIRMED"
    extraction.extracted_text = original.replace("10 December", "15 December")
    extraction.extracted_text_sha256 = hashlib.sha256(extraction.extracted_text.encode()).hexdigest()
    db.commit()
    report = get_submission_result(sub.id, db=db, current_user=SimpleNamespace(role='admin'))
    print(report.student_verdict, report.detected_differences, report.limitations)
    # Either preserve the original evidence, or explicitly separate and flag later conflicts.
    assert not (report.student_verdict == "CONFIRMED" and report.detected_differences)
