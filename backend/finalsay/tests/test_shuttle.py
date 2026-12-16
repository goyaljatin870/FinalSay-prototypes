"""Additional transfer tests using a fresh synthetic student transport notice.
Run from backend via python -m pytest -v <path to this file>.
"""
import hashlib
import pytest
from finalsay.tests.test_finalsay_recheck import corpus
from finalsay.models import Notice
from finalsay.models_iface.comparison_model import MockComparisonModel
from finalsay.services import comparison

TITLE = "Shuttle bus arrangements for convocation"
BODY = """Subject: Shuttle bus arrangements for convocation
Issued by: Registrar
Date: 1 December 2026
Ref No: BUS/2026/110
All students can use the shuttle bus on 10 December 2026. The bus departs from Gate A and arrives at Gate B. The outbound service leaves at 08:00 AM. The return service leaves at 06:00 PM. Passengers must show a valid student card. The journey is free for all students. Bicycles are allowed on the shuttle bus."""

CHANGES = [
    ("Gate A and arrives at Gate B","Gate B and arrives at Gate A"),
    ("Gate A","Gate C"),
    ("The outbound service leaves at 08:00 AM. The return service leaves at 06:00 PM.", "The outbound service leaves at 06:00 PM. The return service leaves at 08:00 AM."),
    ("The journey is free","The journey is paid"),
    ("Bicycles are allowed","Bicycles are banned"),
    ("Bicycles are allowed","Bicycles are not allowed"),
    ("Passengers must show","Drivers must show"),
    ("valid student card","valid student card and a ticket"),
    ("All students can use","All students except commuters can use"),
    ("all students. Bicycles","students living on campus. Bicycles"),
    ("The journey is free for all students. ",""),
    ("Bicycles are allowed on the shuttle bus.",""),
    ("Gate A","Gate 3"),
    ("The journey is free for all students.","The journey is free for all students. Seats must be reserved in advance."),
]
EQUIVALENTS = [
    ("Gate A","Gate A"),
    ("08:00 AM","8:00 AM"),
    ("06:00 PM","18:00"),
    ("All students can use","Every student can use"),
    ("Bicycles are allowed","Bicycles are permitted"),
    ("Passengers must show","Passengers are required to show"),
    ("The journey is free","The journey is free of charge"),
]

@pytest.mark.parametrize("before,after",CHANGES + EQUIVALENTS)
def test_shuttle(corpus,before,after):
    db, official = corpus
    official.title = TITLE
    official.redacted_text = BODY
    official.sha256 = hashlib.sha256(BODY.encode()).hexdigest()
    db.commit()
    assert BODY.count(before) == 1
    body = BODY.replace(before,after)
    sub = Notice(kind="submission", institution_id=official.institution_id,
                 redacted_text=body, sha256=hashlib.sha256(body.encode()).hexdigest(),
                 extraction_quality="extracted")
    db.add(sub)
    db.commit()
    r = comparison.classify_submission(db,sub,model=MockComparisonModel(), threshold=0.20)
    print("RESULT",after,r.student_verdict, r.label)
    if before==after:
        assert r.student_verdict=="CONFIRMED"
    elif (before,after) in CHANGES:
        assert r.student_verdict!="CONFIRMED"
    else:
        assert r.student_verdict!="CONTRADICTED"
