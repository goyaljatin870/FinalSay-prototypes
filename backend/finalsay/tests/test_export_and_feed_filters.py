"""Tests for full streaming CSV export (>2,000 rows + sort + Unicode) and search-scoped feed counts."""

from __future__ import annotations

import csv
import hashlib
import io

from finalsay.models import Institution, Notice


def _auth_header(client, email: str, password: str) -> dict[str, str]:
    res = client.post(
        "/api/auth/login",
        data={"username": email, "password": password},
        headers={"Origin": "https://finalsay.example.edu"},
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_admin_csv_export_handles_over_2000_rows_sort_hindi_and_formula_safety(client, db_session):
    inst = Institution(
        name="Export U",
        slug="export-u",
        source_url="https://export-u.example.edu/notices",
        scrape_type="html_links",
        active=True,
    )
    db_session.add(inst)
    db_session.commit()
    db_session.refresh(inst)

    admin_headers = _auth_header(client, "admin@finalsay.local", "AdminPass12345678!")

    # Empty export -> header row only
    empty_res = client.get(f"/api/admin/notices/export?institution_id={inst.id}", headers=admin_headers)
    assert empty_res.status_code == 200
    assert len(list(csv.reader(io.StringIO(empty_res.text)))) == 1

    # Bulk insert 2,005 official notices + special Hindi/formula/comma/quote row
    rows = []
    for idx in range(2005):
        title = f"Notice {idx:04d}" if idx > 0 else '=CMD("calc"), "सूचना", परीक्षा'
        text = f"Official notice body {idx}"
        rows.append(
            Notice(
                kind="official",
                institution_id=inst.id,
                title=title,
                redacted_text=text,
                sha256=hashlib.sha256(f"{idx}:{text}".encode("utf-8")).hexdigest(),
                extraction_quality="extracted",
                admin_status="active",
                is_current=True,
            )
        )
    db_session.bulk_save_objects(rows)
    db_session.commit()

    full_res = client.get(
        f"/api/admin/notices/export?institution_id={inst.id}&sort=oldest",
        headers=admin_headers,
    )
    assert full_res.status_code == 200
    parsed = list(csv.reader(io.StringIO(full_res.text)))
    assert len(parsed) == 2006  # header + 2005 rows (no 2,000 cutoff)
    # First data row (oldest) must escape leading '=' and preserve Hindi + quotes
    assert parsed[1][2].startswith("'=CMD")
    assert "सूचना" in parsed[1][2]


def test_student_feed_month_and_undated_counts_match_search_scope(client, db_session):
    from datetime import date

    inst = Institution(
        name="Feed Scope U",
        slug="feed-scope-u",
        source_url="https://feed-scope.example.edu/notices",
        scrape_type="html_links",
        active=True,
    )
    db_session.add(inst)
    db_session.commit()
    db_session.refresh(inst)

    n1 = Notice(
        kind="official",
        institution_id=inst.id,
        title="Hostel Allotment Schedule",
        redacted_text="Hostel allotment opens in August.",
        published_on=date(2026, 8, 10),
        sha256=hashlib.sha256(b"hostel-aug").hexdigest(),
        extraction_quality="extracted",
        admin_status="active",
        source_state="active",
        is_current=True,
    )
    n2 = Notice(
        kind="official",
        institution_id=inst.id,
        title="Examination Timetable",
        redacted_text="End semester exams in November.",
        published_on=date(2026, 11, 5),
        sha256=hashlib.sha256(b"exam-nov").hexdigest(),
        extraction_quality="extracted",
        admin_status="active",
        source_state="active",
        is_current=True,
    )
    n3 = Notice(
        kind="official",
        institution_id=inst.id,
        title="Undated Examination Guidelines",
        redacted_text="General examination rules.",
        published_on=None,
        sha256=hashlib.sha256(b"exam-undated").hexdigest(),
        extraction_quality="extracted",
        admin_status="active",
        source_state="active",
        is_current=True,
    )
    db_session.add_all([n1, n2, n3])
    db_session.commit()

    headers = _auth_header(client, "student@finalsay.local", "Student123!")
    assert client.patch("/api/auth/me/institution", json={"institution_id": inst.id}, headers=headers).status_code == 200

    res = client.get("/api/notices/student/feed?q=Examination", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert body["undated_count"] == 1
    assert body["months"] == [{"month": "2026-11", "count": 1}]
