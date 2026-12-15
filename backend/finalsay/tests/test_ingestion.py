"""Ingestion tests: source-key idempotency, student submit
returns a classified result, sources CRUD, and issuer publishing."""

from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import select

from finalsay.adapters.base import RawNotice
from finalsay.models import (
    Institution,
    Notice,
    NoticeField,
    RelationEdge,
    ReviewCase,
    ScrapeProgress,
    ScrapeRun,
    User,
)
from finalsay.services import comparison
from finalsay.services import ingestion


def test_submission_title_parses_curly_quoted_wrapped_ocr_subject():
    text = (
        "NOTIFICATION\n\n"
        "\u2018Subject: Filling up Examination form for Regular, NCWEB & SOL students for\n"
        "\u2018Session December 2026-2027 Examination of date reg.\n\n"
        "In continuation to our earlier Notification Ref. No. Exam-VII/2028/01"
    )
    assert ingestion._extract_title(text) == (
        "Filling up Examination form for Regular, NCWEB & SOL students for "
        "Session December 2026-2027 Examination of date reg"
    )


def test_submission_title_parses_du_course_result_heading_without_subject():
    text = (
        "S.NO.AER/2026/676\n\n"
        "UNIVERSITY OF DELHI\n\n"
        "CERTIFICATE COURSE IN TIBETAN LANGUAGE EXAMINATION, 2026\n\n"
        "The following Candidates are declared to have Passed the Examination"
    )
    assert ingestion._extract_title(text) == "CERTIFICATE COURSE IN TIBETAN LANGUAGE"


def test_persisted_result_endpoint_returns_latest_reviewed_comparison(client, db_session):
    institution = Institution(
        name="Result University", slug="persisted-result-test", active=True
    )
    db_session.add(institution)
    db_session.commit()
    register = client.post(
        "/api/auth/register",
        json={
            "email": "persisted-result@example.com",
            "password": "secret123",
            "institution_id": institution.id,
        },
    )
    assert register.status_code == 201, register.text
    user_row = db_session.scalar(
        select(User).where(User.email == "persisted-result@example.com")
    )
    official = Notice(
        kind="official",
        institution_id=institution.id,
        title="Exam timetable",
        redacted_text="Official listing: Exam timetable",
        extraction_quality="listing_only",
    )
    db_session.add(official)
    db_session.flush()
    submission = Notice(
        kind="submission",
        institution_id=institution.id,
        submitted_by=user_row.id,
        title="Exam timetable",
        redacted_text="Exam timetable",
        extraction_quality="student_submitted",
    )
    db_session.add(submission)
    db_session.flush()
    edge = RelationEdge(
        src_notice_id=submission.id,
        dst_notice_id=official.id,
        label="unresolved",
        confidence=0.91,
        rationale="Portal listing only; routed to reviewer.",
        model="semantic-nli-deberta-v3-small",
        status="unresolved",
    )
    db_session.add(edge)
    db_session.flush()
    db_session.add(ReviewCase(edge_id=edge.id, status="open", assigned_role="reviewer"))
    db_session.commit()

    login = client.post(
        "/api/auth/login",
        data={"username": "persisted-result@example.com", "password": "secret123"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    result = client.get(
        f"/api/ingest/submissions/{submission.id}/result",
        headers=_auth(token),
    )

    assert result.status_code == 200
    assert result.json()["candidate_id"] == official.id
    assert result.json()["label"] == "unresolved"
    assert result.json()["gated"] is True
    assert result.json()["rationale"] == "Portal listing only; routed to reviewer."


def _token(client, make_user, email, password, role):
    # Public register only creates students; provision privileged roles the way
    # the seed does (directly), then log in through the normal flow.
    if role == "student":
        client.post(
            "/api/auth/register",
            json={"email": email, "password": password},
        )
    else:
        make_user(email, password, role)
    resp = client.post(
        "/api/auth/login", data={"username": email, "password": password}
    )
    return resp.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_fetch_all_is_idempotent_for_stable_source_keys(db_session):
    first = ingestion.fetch_all(
        db_session, include_live_sources=False, include_fixtures=True
    )
    db_session.commit()
    officials_1 = db_session.query(Notice).filter(Notice.kind == "official").count()

    second = ingestion.fetch_all(
        db_session, include_live_sources=False, include_fixtures=True
    )
    db_session.commit()
    officials_2 = db_session.query(Notice).filter(Notice.kind == "official").count()

    assert first["created"] > 0
    assert officials_1 == officials_2  # no duplicates on re-run
    assert second["created"] == 0
    assert second["skipped"] == officials_1


def test_distinct_official_source_keys_keep_identical_notice_text(db_session):
    institution = ingestion.get_or_create_institution(
        db_session, "duplicate-text-source", "Duplicate Text University",
        "https://example.edu/notices",
    )
    text = (
        "Issued by: Duplicate Text University\n"
        "Subject: Examination schedule\n"
        "The examination begins on 15 December 2026."
    )
    first = RawNotice(
        text=text,
        source_url="https://example.edu/notices/exam-a.pdf",
        institution_slug=institution.slug,
        external_id="exam-a",
        metadata={"title": "Examination schedule"},
    )
    second = RawNotice(
        text=text,
        source_url="https://example.edu/notices/exam-b.pdf",
        institution_slug=institution.slug,
        external_id="exam-b",
        metadata={"title": "Examination schedule"},
    )

    notice_a, outcome_a = ingestion.upsert_official(db_session, first, institution)
    notice_b, outcome_b = ingestion.upsert_official(db_session, second, institution)
    duplicate_b, duplicate_outcome = ingestion.upsert_official(
        db_session, second, institution
    )

    assert outcome_a == outcome_b == "created"
    assert notice_a.id != notice_b.id
    assert notice_a.sha256 == notice_b.sha256
    assert duplicate_b.id == notice_b.id
    assert duplicate_outcome == "unchanged"


def test_fetch_all_excludes_fictional_fixtures_by_default(db_session):
    summary = ingestion.fetch_all(db_session, include_live_sources=False)

    assert summary["created"] == 0
    assert summary["institutions"] == []
    assert db_session.query(Institution).count() == 0
    assert db_session.query(Notice).count() == 0


def test_fetch_all_can_target_one_configured_source(db_session, monkeypatch):
    import finalsay.adapters.live as live

    sources = [
        Institution(
            name=f"{slug} University", slug=slug,
            source_url=url, scrape_type=scraper,
            active=True, scrape_enabled=True,
        )
        for slug, url, scraper in (
            ("target-source", "https://vtu.ac.in/category/examination/", "vtu_examination"),
            ("untargeted-source", "https://exam.du.ac.in/exam/index.php/notifications", "du_examination"),
        )
    ]
    db_session.add_all(sources)
    db_session.flush()
    fetched = []

    class EmptyAdapter:
        errors = []
        supports_backfill = False

        def __init__(self, institution):
            self.slug = institution.slug
            self.name = institution.name
            self.base_url = institution.source_url

        def fetch(self):
            fetched.append(self.slug)
            return []

    monkeypatch.setattr(live, "create_live_adapter", EmptyAdapter)
    summary = ingestion.fetch_all(db_session, source_slugs={"target-source"})

    assert fetched == ["target-source"]
    assert [item["slug"] for item in summary["institutions"]] == ["target-source"]


def test_complete_source_snapshot_marks_missing_rows_removed(db_session, monkeypatch):
    import finalsay.adapters.live as live

    institution = Institution(
        name="Snapshot University", slug="snapshot-university",
        source_url="https://vtu.ac.in/category/examination/",
        scrape_type="vtu_examination", active=True, scrape_enabled=True,
    )
    db_session.add(institution)
    db_session.flush()
    present_key = "vtu:present"
    removed_key = "vtu:removed"
    present_url = "https://vtu.ac.in/notices/present.pdf"
    removed_url = "https://vtu.ac.in/notices/removed.pdf"
    present, _ = ingestion.upsert_official(
        db_session,
        RawNotice(
            text="Issued by: Snapshot University\nSubject: Current exam timetable\nThe exam timetable is available.",
            source_url=present_url, institution_slug=institution.slug,
            external_id=present_key, metadata={"title": "Current exam timetable"},
        ),
        institution,
    )
    removed, _ = ingestion.upsert_official(
        db_session,
        RawNotice(
            text="Issued by: Snapshot University\nSubject: Old exam timetable\nThe old timetable is available.",
            source_url=removed_url, institution_slug=institution.slug,
            external_id=removed_key, metadata={"title": "Old exam timetable"},
        ),
        institution,
    )
    manually_published = ingestion.publish_official(
        db_session,
        text="Issued by: Snapshot University\nSubject: Manual campus update\nThis is an issuer-uploaded notice.",
        institution=institution,
        source_url="https://vtu.ac.in/issuer/manual-campus-update.pdf",
    )
    db_session.flush()

    class SnapshotAdapter:
        errors = []
        supports_backfill = False
        source_snapshot_complete = True
        source_snapshot_keys = {present_key}

        def __init__(self, source):
            self.slug = source.slug
            self.name = source.name
            self.base_url = source.source_url

        def fetch(self):
            return [RawNotice(
                text="Issued by: Snapshot University\nSubject: Current exam timetable\nThe exam timetable is available.",
                source_url=present_url, institution_slug=institution.slug,
                external_id=present_key, metadata={"title": "Current exam timetable"},
            )]

    monkeypatch.setattr(live, "create_live_adapter", SnapshotAdapter)
    summary = ingestion.fetch_all(db_session)

    assert summary["removed"] == 1
    assert present.source_state == "active"
    assert present.source_removed_at is None
    assert removed.source_state == "removed"
    assert removed.source_removed_at is not None
    assert manually_published.source_state == "active"
    assert manually_published.source_removed_at is None


def test_incomplete_source_snapshot_never_marks_rows_removed(db_session, monkeypatch):
    import finalsay.adapters.live as live

    institution = Institution(
        name="Partial Snapshot University", slug="partial-snapshot-university",
        source_url="https://vtu.ac.in/category/examination/",
        scrape_type="vtu_examination", active=True, scrape_enabled=True,
    )
    db_session.add(institution)
    db_session.flush()
    notice, _ = ingestion.upsert_official(
        db_session,
        RawNotice(
            text="Issued by: Partial Snapshot University\nSubject: Timetable\nThe timetable is current.",
            source_url="https://vtu.ac.in/notices/timetable.pdf",
            institution_slug=institution.slug, external_id="vtu:still-present",
            metadata={"title": "Timetable"},
        ),
        institution,
    )

    class IncompleteAdapter:
        errors = ["catalog page temporarily unavailable"]
        supports_backfill = False
        source_snapshot_complete = False
        source_snapshot_keys = set()

        def __init__(self, source):
            self.slug = source.slug
            self.name = source.name
            self.base_url = source.source_url

        def fetch(self):
            return []

    monkeypatch.setattr(live, "create_live_adapter", IncompleteAdapter)
    summary = ingestion.fetch_all(db_session)

    assert summary["removed"] == 0
    assert notice.source_state == "active"
    assert notice.source_removed_at is None


def test_admin_notice_review_api_is_admin_only_and_filters_student_feed(client, make_user, db_session):
    institution = Institution(name="Review University", slug="review-university", active=True)
    db_session.add(institution)
    db_session.flush()
    notice = Notice(
        kind="official",
        institution_id=institution.id,
        title="Examination timetable",
        redacted_text="Subject: Examination timetable",
        source_url="https://vtu.ac.in/notices/timetable.pdf",
    )
    db_session.add(notice)
    db_session.commit()
    admin_token = _token(client, make_user, "notice-admin@example.com", "secret123", "admin")
    student_token = _token(client, make_user, "notice-student@example.com", "secret123", "student")

    listed = client.get("/api/admin/notices", headers=_auth(admin_token))
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["redacted_text"] == "Subject: Examination timetable"
    assert client.get("/api/admin/notices", headers=_auth(student_token)).status_code == 403

    flagged = client.patch(
        f"/api/admin/notices/{notice.id}/review",
        headers=_auth(admin_token),
        json={"status": "flagged", "note": "Check extracted publication date."},
    )
    assert flagged.status_code == 200
    assert flagged.json()["admin_status"] == "flagged"
    assert flagged.json()["admin_review_note"] == "Check extracted publication date."

    # The public student feed never offers a notice that an admin has flagged.
    student = db_session.query(User).filter(User.email == "notice-student@example.com").one()
    student.institution_id = institution.id
    db_session.commit()
    feed = client.get("/api/notices", headers=_auth(student_token))
    assert feed.status_code == 200
    assert all(item["id"] != notice.id for item in feed.json())


def test_ingested_source_date_is_stored_separately_and_notice_is_candidate_retrievable(db_session):
    institution = ingestion.get_or_create_institution(
        db_session, "scraped-test", "Scraped Test University", "https://www.thapar.edu"
    )
    raw = RawNotice(
        text=(
            "Issued by: Scraped Test University\nSubject: End-semester examination timetable\n"
            "The odd-semester examinations will be held in December."
        ),
        source_url="https://www.thapar.edu/notices/exams.pdf",
        institution_slug="scraped-test",
        external_id="https://www.thapar.edu/notices/exams.pdf",
        metadata={"title": "End-semester examination timetable", "source_date": "12 October 2026"},
    )
    official, result = ingestion.upsert_official(db_session, raw, institution)
    assert result == "created"
    assert official.published_date == "12 October 2026"

    submission = ingestion.create_submission(
        db_session,
        text=(
            "Subject: End-semester examination timetable\n"
            "The odd-semester examinations timetable will be held in December."
        ),
        institution_id=institution.id,
    )
    assert submission.title == "End-semester examination timetable"

    class SemanticRanker:
        name = "semantic-test-ranker"

        def rank_candidates(self, _submission, officials):
            return [(notice, 0.92, 0.90) for notice in officials]

    candidates = comparison.retrieve_candidates(db_session, submission, model=SemanticRanker())
    assert candidates
    assert candidates[0].notice.id == official.id
    assert candidates[0].semantic_similarity == 0.90


def test_upsert_repairs_broken_unicode_in_real_source_text_and_title(db_session):
    institution = ingestion.get_or_create_institution(
        db_session, "unicode-test", "Unicode Test University", "https://mu.ac.in/circular.php"
    )
    raw = RawNotice(
        text="Official circular ðŸŽ“ with malformed extracted text \ud83c",
        source_url="https://mu.ac.in/admin/upload/circular/unicode-test.pdf",
        institution_slug="unicode-test",
        external_id="mumbai:unicode-test",
        metadata={"title": "Circular \ud83c", "source_date": "10 November 2026"},
    )

    notice, outcome = ingestion.upsert_official(db_session, raw, institution)
    db_session.commit()

    assert outcome == "created"
    assert notice.title == "Circular \ufffd"
    assert "ðŸŽ“" in notice.redacted_text
    assert "\ufffd" in notice.redacted_text
    assert "\ud83c" not in notice.redacted_text


def test_live_source_backfill_cursor_persists_and_advances_after_success(db_session, monkeypatch):
    import finalsay.adapters.live as live

    institution = Institution(
        name="Cursor University",
        slug="cursor-university",
        source_url="https://www.thapar.edu/notices",
        scrape_type="thapar_html",
        scrape_enabled=True,
        active=True,
    )
    db_session.add(institution)
    db_session.flush()
    step = {"value": 0}

    class PagedAdapter:
        slug = "cursor-university"
        name = "Cursor University"
        base_url = "https://www.thapar.edu"
        errors = []
        supports_backfill = True
        backfill_complete = False
        backfill_next_cursor = None
        source_snapshot_cursor = None

        def __init__(self, next_cursor, complete):
            self.backfill_next_cursor = next_cursor
            self.complete_after_fetch = complete
            self.source_snapshot_cursor = (
                "https://www.thapar.edu/notices/snapshot/next"
                if not complete else None
            )

        def fetch(self):
            self.backfill_complete = self.complete_after_fetch
            self.source_snapshot_complete = self.complete_after_fetch
            self.source_snapshot_keys = {
                "https://www.thapar.edu/notices/exam.pdf"
            }
            return [RawNotice(
                text="Issued by: Cursor University\nSubject: Official exam timetable\nExam timetable revised for winter.",
                source_url="https://www.thapar.edu/notices/exam.pdf",
                institution_slug="cursor-university",
                external_id="https://www.thapar.edu/notices/exam.pdf",
                metadata={
                    "attachment_url": "https://www.thapar.edu/notices/exam.pdf",
                    "source_etag": '"v1"',
                    "source_last_modified": "Mon, 16 Nov 2026 10:00:00 GMT",
                },
            )]

    def fake_create(_institution):
        step["value"] += 1
        if step["value"] == 1:
            return PagedAdapter("https://www.thapar.edu/notices/page/3", False)
        return PagedAdapter(None, True)

    monkeypatch.setattr(live, "create_live_adapter", fake_create)
    ingestion.fetch_all(db_session, include_fixtures=False)
    progress = db_session.get(ScrapeProgress, institution.id)
    assert progress.cursor == "https://www.thapar.edu/notices/page/3"
    assert progress.backfill_complete is False
    assert progress.snapshot_cursor == "https://www.thapar.edu/notices/snapshot/next"
    assert "exam.pdf" in progress.snapshot_keys_json
    notice = db_session.query(Notice).filter(Notice.kind == "official").one()
    assert notice.source_document_url == "https://www.thapar.edu/notices/exam.pdf"
    assert notice.source_etag == '"v1"'
    assert notice.source_last_modified == "Mon, 16 Nov 2026 10:00:00 GMT"

    ingestion.fetch_all(db_session, include_fixtures=False)
    assert progress.cursor is None
    assert progress.backfill_complete is True
    assert progress.snapshot_cursor is None
    assert progress.snapshot_keys_json == "[]"
    assert progress.snapshot_completed_at is not None


def test_scheduled_source_batches_commit_independently(db_session, monkeypatch):
    """A later source failure must not roll back an earlier source's work."""
    from sqlalchemy import select

    from finalsay.db import SessionLocal

    sources = [
        Institution(
            name="First University",
            slug="first-university",
            source_url="https://vtu.ac.in/category/examination/",
            scrape_type="vtu_examination",
            active=True,
            scrape_enabled=True,
        ),
        Institution(
            name="Second University",
            slug="second-university",
            source_url="https://exam.du.ac.in/exam/index.php/notifications",
            scrape_type="du_examination",
            active=True,
            scrape_enabled=True,
        ),
    ]
    db_session.add_all(sources)
    db_session.commit()

    class Adapter:
        errors = []
        supports_backfill = False

        def __init__(self, institution):
            self.slug = institution.slug
            self.name = institution.name
            self.base_url = institution.source_url
            self.fail = institution.slug == "second-university"

        def fetch(self):
            if self.fail:
                raise OSError("second source is unavailable")
            return [RawNotice(
                text=(
                    "Issued by: First University\nSubject: Exam timetable\n"
                    "The examination timetable is now available."
                ),
                source_url="https://vtu.ac.in/notices/current-timetable.pdf",
                institution_slug=self.slug,
                external_id="vtu:current-timetable",
                metadata={"extraction_quality": "extracted"},
            )]

    monkeypatch.setattr(
        "finalsay.adapters.live.create_live_adapter",
        lambda institution: Adapter(institution),
    )
    summary = ingestion.fetch_all(db_session, commit_each_source=True)

    assert summary["created"] == 1
    assert summary["errors"] == 1
    assert [row["status"] for row in summary["institutions"]] == ["ok", "error"]

    # Read through a separate session to prove the first transaction was
    # committed before the second source failed.
    verify = SessionLocal()
    try:
        first = verify.scalar(
            select(Notice).where(
                Notice.kind == "official",
                Notice.source_key == "vtu:current-timetable",
            )
        )
        runs = verify.scalars(select(ScrapeRun).order_by(ScrapeRun.id)).all()
        assert first is not None
        assert len(runs) == 2
        assert [run.status for run in runs] == ["ok", "error"]
        assert "second source is unavailable" in (runs[1].error or "")
    finally:
        verify.close()


def test_admin_fetch_endpoint_no_duplicates(client: TestClient, make_user, monkeypatch):
    token = _token(client, make_user, "admin1@example.com", "s3cret12", "admin")

    source = client.post(
        "/api/ingest/sources",
        json={
            "name": "Test Live University",
            "slug": "test-live-university",
            "source_url": "https://www.thapar.edu/students/pages/dean-academics-notice-board",
            "scrape_type": "thapar_html",
            "scrape_enabled": True,
        },
        headers=_auth(token),
    )
    assert source.status_code == 201, source.text

    class FakeLiveAdapter:
        slug = "test-live-university"
        name = "Test Live University"
        base_url = "https://www.thapar.edu"
        errors = []

        def fetch(self):
            return [RawNotice(
                text="Issued by: Test Live University\nSubject: Test notice\nA public test notice.",
                source_url="https://www.thapar.edu/test-notice.pdf",
                institution_slug=self.slug,
                external_id="https://www.thapar.edu/test-notice.pdf",
                metadata={"title": "Test notice"},
            )]

    monkeypatch.setattr(
        "finalsay.adapters.live.create_live_adapter", lambda _institution: FakeLiveAdapter()
    )
    r1 = client.post("/api/ingest/fetch", headers=_auth(token))
    assert r1.status_code == 200, r1.text
    created_1 = r1.json()["created"]
    assert created_1 > 0

    r2 = client.post("/api/ingest/fetch", headers=_auth(token))
    assert r2.status_code == 200, r2.text
    assert r2.json()["created"] == 0

    # Confirm the browse endpoint sees a stable count.
    listing = client.get("/api/notices", headers=_auth(token))
    assert listing.status_code == 200
    assert len(listing.json()) == created_1


def test_fetch_requires_admin(client: TestClient, make_user):
    student = _token(client, make_user, "stud2@example.com", "s3cret12", "student")
    resp = client.post("/api/ingest/fetch", headers=_auth(student))
    assert resp.status_code == 403


def test_submit_paste_returns_classified_result(client: TestClient, make_user, db_session):
    institution = Institution(
        name="Submission Test University", slug="submission-test-university",
        scrape_type="vtu_examination", active=True,
    )
    db_session.add(institution)
    db_session.flush()
    db_session.add(
        Notice(
            kind="official",
            institution_id=institution.id,
            title="Mid-term examination schedule",
            redacted_text="The mid-term examination schedule remains in effect.",
        )
    )
    db_session.commit()
    student = _token(client, make_user, "stud3@example.com", "s3cret12", "student")
    assigned = client.patch(
        "/api/auth/me/institution",
        json={"institution_id": institution.id},
        headers=_auth(student),
    )
    assert assigned.status_code == 200, assigned.text
    resp = client.post(
        "/api/ingest/submit",
        data={
            "text": "The mid-term examination has been cancelled until further notice.",
        },
        headers=_auth(student),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["submission_id"] > 0
    assert body["edge_id"] > 0
    assert body["label"] in (
        "consistent",
        "contradictory",
        "superseded",
        "corrected",
        "extended",
        "cancelled",
        "unresolved",
    )
    assert "cancel" in body["rationale"].lower() or body["label"] == "unresolved"


def test_typed_schedule_claim_api_returns_same_evidence_notice_as_persisted_result(
    client: TestClient, make_user, db_session, monkeypatch
):
    from finalsay.models_iface.comparison_model import MockComparisonModel

    institution = Institution(
        name="Thapar Test University", slug="thapar-claim-test",
        scrape_type="thapar_html", active=True,
    )
    db_session.add(institution)
    db_session.flush()
    relevant = Notice(
        kind="official", institution_id=institution.id,
        title="Hostel Retention Notice (EVEN Sem 2026-27)",
        published_date="12 November 2026",
        extraction_quality="extracted",
        redacted_text=(
            "Date: 12 Nov 2026\n"
            "NOTICE â€“ Hostel Retention & Fee Payment for EVEN Semester 2026â€“27\n"
            "UG / TSLAS 3rd Year\n15 Nov to 25 Nov, 2026\n"
        ),
        source_url="https://example.test/retention.pdf",
    )
    decoy = Notice(
        kind="official", institution_id=institution.id,
        title="Hostel Allotment for Odd Semester 2026-27",
        published_date="03 March 2026", extraction_quality="extracted",
        redacted_text="Hostel allotment fee payment and room booking for UG 3rd Year.",
    )
    db_session.add_all([relevant, decoy])
    db_session.commit()

    class _SemanticDecoyFirst(MockComparisonModel):
        def rank_candidates(self, _submission, _officials):
            return [(decoy, 0.377, 0.593), (relevant, 0.320, 0.534)]

        def classify(self, _premise, _hypothesis):
            raise AssertionError("typed deadline claims should use schedule evidence")

    monkeypatch.setattr(comparison, "get_comparison_model", lambda: _SemanticDecoyFirst())
    token = _token(client, make_user, "thapar-claim@example.com", "s3cret12", "student")
    assigned = client.patch(
        "/api/auth/me/institution", json={"institution_id": institution.id},
        headers=_auth(token),
    )
    assert assigned.status_code == 200, assigned.text

    response = client.post(
        "/api/ingest/submit",
        data={"text": "hostel fee payment deadline for ug 3rd year girls is 30 november"},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["candidate_id"] == relevant.id
    assert body["label"] == "contradictory"
    assert body["student_verdict"] == "CONTRADICTED"
    assert "30 November 2026 is outside" in body["student_summary"]
    assert db_session.get(Notice, body["submission_id"]).submission_mode == "claim"

    persisted = client.get(
        f"/api/ingest/submissions/{body['submission_id']}/result", headers=_auth(token)
    )
    assert persisted.status_code == 200, persisted.text
    assert persisted.json()["candidate_id"] == body["candidate_id"]
    assert persisted.json()["student_summary"] == body["student_summary"]
    assert persisted.json()["student_verdict"] == body["student_verdict"]

    rechecked = client.post(
        f"/api/compare/{body['submission_id']}", headers=_auth(token)
    )
    assert rechecked.status_code == 200, rechecked.text
    assert rechecked.json()["candidate_id"] == body["candidate_id"]
    assert rechecked.json()["student_summary"] == body["student_summary"]
    assert rechecked.json()["student_verdict"] == body["student_verdict"]


def test_submit_without_input_is_422(client: TestClient, make_user):
    student = _token(client, make_user, "stud4@example.com", "s3cret12", "student")
    resp = client.post("/api/ingest/submit", data={}, headers=_auth(student))
    assert resp.status_code == 422


def test_submit_rejects_whitespace_only_text(client: TestClient, make_user):
    student = _token(client, make_user, "empty-text@example.com", "s3cret12", "student")
    resp = client.post(
        "/api/ingest/submit", data={"text": " \n  "}, headers=_auth(student)
    )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "Provide either a file (pdf/image) or pasted text."


def test_submit_rejects_overlong_pasted_text(client: TestClient, make_user):
    student = _token(client, make_user, "long-text@example.com", "s3cret12", "student")
    response = client.post(
        "/api/ingest/submit",
        data={"text": "x" * 100_001},
        headers=_auth(student),
    )
    assert response.status_code == 413
    assert "100,000 character limit" in response.json()["detail"]


def test_submit_rejects_upload_over_size_limit_without_persisting(
    client: TestClient, make_user, db_session, monkeypatch
):
    import finalsay.api.ingestion as ingestion_api

    institution = Institution(
        name="Upload Limit University", slug="upload-limit-university",
        scrape_type="vtu_examination", active=True,
    )
    db_session.add(institution)
    db_session.flush()
    db_session.add(Notice(
        kind="official", institution_id=institution.id,
        title="Reference", redacted_text="Reference notice text.",
    ))
    db_session.commit()
    student = _token(client, make_user, "upload-limit@example.com", "s3cret12", "student")
    client.patch(
        "/api/auth/me/institution", json={"institution_id": institution.id},
        headers=_auth(student),
    )
    monkeypatch.setattr(ingestion_api, "MAX_SUBMISSION_UPLOAD_BYTES", 8)

    response = client.post(
        "/api/ingest/submit",
        files={"file": ("oversized.pdf", b"x" * 9, "application/pdf")},
        headers=_auth(student),
    )

    assert response.status_code == 413
    assert "20 MB limit" in response.json()["detail"]
    assert db_session.query(Notice).filter(Notice.kind == "submission").count() == 0


def test_submit_reports_empty_and_corrupt_pdfs_as_client_errors(
    client: TestClient, make_user, db_session
):
    institution = Institution(
        name="PDF Error University", slug="pdf-error-university",
        scrape_type="thapar_html", active=True,
    )
    db_session.add(institution)
    db_session.flush()
    db_session.add(Notice(
        kind="official", institution_id=institution.id,
        title="Reference", redacted_text="Reference notice text.",
    ))
    db_session.commit()
    student = _token(client, make_user, "pdf-errors@example.com", "s3cret12", "student")
    client.patch(
        "/api/auth/me/institution", json={"institution_id": institution.id},
        headers=_auth(student),
    )

    for payload in (b"", b"not a PDF"):
        response = client.post(
            "/api/ingest/submit",
            files={"file": ("notice.pdf", payload, "application/pdf")},
            headers=_auth(student),
        )
        assert response.status_code == 422, response.text
        assert "PDF" in response.json()["detail"]

    assert db_session.query(Notice).filter(Notice.kind == "submission").count() == 0


def test_submit_rejects_unsupported_upload_format(client: TestClient, make_user, db_session):
    institution = Institution(
        name="Unsupported File University", slug="unsupported-file-university",
        scrape_type="thapar_html", active=True,
    )
    db_session.add(institution)
    db_session.flush()
    db_session.add(Notice(
        kind="official", institution_id=institution.id,
        title="Reference", redacted_text="Reference notice text.",
    ))
    db_session.commit()
    student = _token(client, make_user, "unsupported-file@example.com", "s3cret12", "student")
    client.patch(
        "/api/auth/me/institution", json={"institution_id": institution.id},
        headers=_auth(student),
    )

    response = client.post(
        "/api/ingest/submit",
        files={"file": ("notice.docx", b"not a supported document", "application/octet-stream")},
        headers=_auth(student),
    )

    assert response.status_code == 415
    assert db_session.query(Notice).filter(Notice.kind == "submission").count() == 0


def test_real_thapar_pdf_upload_is_compared_and_persisted(
    client: TestClient, make_user, db_session
):
    from pathlib import Path

    from finalsay.services import extraction

    pdf_path = Path(__file__).parent / "fixtures" / "thapar-hostel-retention.pdf"
    pdf_bytes = pdf_path.read_bytes()
    official_text = extraction.text_from_pdf(pdf_bytes)
    institution = Institution(
        name="Thapar Institute of Engineering and Technology",
        slug="real-thapar-pdf-test", scrape_type="thapar_html", active=True,
    )
    db_session.add(institution)
    db_session.flush()
    official = Notice(
        kind="official", institution_id=institution.id,
        title="Hostel Retention Notice (EVEN Sem 2026-27)",
        redacted_text=extraction.redact(official_text),
        source_url=(
            "https://www.thapar.edu/upload/files/"
            "TIET-Hostel%20Retention%20Notice%20%28EVEN%202026-27%29.pdf"
        ),
        extraction_quality="extracted",
    )
    db_session.add(official)
    db_session.commit()
    student = _token(client, make_user, "real-thapar-upload@example.com", "s3cret12", "student")
    client.patch(
        "/api/auth/me/institution", json={"institution_id": institution.id},
        headers=_auth(student),
    )

    response = client.post(
        "/api/ingest/submit",
        files={"file": (pdf_path.name, pdf_bytes, "application/pdf")},
        headers=_auth(student),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["candidate_id"] == official.id
    assert body["candidate_source_url"] == official.source_url
    assert body["label"] in {
        "consistent", "contradictory", "superseded", "unresolved",
        "corrected", "extended", "cancelled",
    }
    db_session.expire_all()
    saved = db_session.get(Notice, body["submission_id"])
    assert saved is not None
    assert saved.submitted_by == make_user(
        "real-thapar-upload@example.com", "s3cret12", "student"
    ).id
    assert saved.institution_id == institution.id
    assert saved.submission_mode == "document"
    assert len(saved.redacted_text or "") > 500
    assert db_session.scalar(
        select(RelationEdge).where(RelationEdge.src_notice_id == saved.id)
    ) is not None


def test_submit_image_without_ocr_engine_is_422(client: TestClient, make_user, monkeypatch, db_session):
    """With no Tesseract engine, image upload degrades to 422 asking for text."""
    from finalsay.services import extraction

    monkeypatch.setattr(extraction, "_tesseract_available", lambda: None)
    institution = Institution(
        name="OCR Test University", slug="ocr-test-university", active=True,
        scrape_type="thapar_html",
    )
    db_session.add(institution)
    db_session.flush()
    db_session.add(
        Notice(
            kind="official",
            institution_id=institution.id,
            title="OCR source notice",
            redacted_text="An official OCR test notice.",
        )
    )
    db_session.commit()
    student = _token(client, make_user, "stud5@example.com", "s3cret12", "student")
    assigned = client.patch(
        "/api/auth/me/institution",
        json={"institution_id": institution.id},
        headers=_auth(student),
    )
    assert assigned.status_code == 200, assigned.text
    # A tiny fake PNG payload; extraction should raise OcrUnavailable -> 422.
    files = {"file": ("scan.png", b"\x89PNG\r\n\x1a\nfake", "image/png")}
    resp = client.post("/api/ingest/submit", files=files, headers=_auth(student))
    assert resp.status_code == 422, resp.text


def test_sources_crud(client: TestClient, make_user):
    admin = _token(client, make_user, "admin3@example.com", "s3cret12", "admin")

    created = client.post(
        "/api/ingest/sources",
        json={
            "name": "Test Uni",
            "slug": "test-uni",
            "source_url": "https://vtu.ac.in/category/examination/",
            "scrape_type": "vtu_examination",
        },
        headers=_auth(admin),
    )
    assert created.status_code == 201, created.text
    assert created.json()["slug"] == "test-uni"

    # Add an institution with generic scraper on custom domain -> 201
    generic_res = client.post(
        "/api/ingest/sources",
        json={
            "name": "Custom College",
            "slug": "custom-college",
            "source_url": "https://customcollege.edu/notices",
            "scrape_type": "generic_html",
        },
        headers=_auth(admin),
    )
    assert generic_res.status_code == 201, generic_res.text
    assert generic_res.json()["scrape_type"] == "generic_html"

    # Duplicate slug -> 409.
    dup = client.post(
        "/api/ingest/sources",
        json={
            "name": "Test Uni",
            "slug": "test-uni",
            "source_url": "https://vtu.ac.in/category/examination/",
            "scrape_type": "vtu_examination",
        },
        headers=_auth(admin),
    )
    assert dup.status_code == 409

    fixture = client.post(
        "/api/ingest/sources",
        json={
            "name": "Fictional Test Source",
            "slug": "fictional-test-source",
            "scrape_type": "fixture",
        },
        headers=_auth(admin),
    )
    assert fixture.status_code == 422

    listing = client.get("/api/ingest/sources", headers=_auth(admin))
    assert listing.status_code == 200
    assert any(i["slug"] == "test-uni" for i in listing.json())


def test_admin_can_persist_poll_interval_and_public_roles_cannot_change_it(client, make_user):
    admin = _token(client, make_user, "poll-schedule-admin@example.com", "s3cret12", "admin")
    student = _token(client, make_user, "poll-schedule-student@example.com", "s3cret12", "student")

    initial = client.get("/api/ingest/schedule", headers=_auth(admin))
    assert initial.status_code == 200
    # API tests disable the background thread through the environment.
    assert initial.json()["interval_seconds"] == 0

    saved = client.put(
        "/api/ingest/schedule",
        json={"interval_seconds": 1_800},
        headers=_auth(admin),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["interval_seconds"] == 1_800
    assert client.get("/api/ingest/schedule", headers=_auth(admin)).json() == saved.json()

    invalid = client.put(
        "/api/ingest/schedule",
        json={"interval_seconds": 1_200},
        headers=_auth(admin),
    )
    assert invalid.status_code == 422
    assert client.put(
        "/api/ingest/schedule",
        json={"interval_seconds": 7_200},
        headers=_auth(student),
    ).status_code == 403


def test_cron_poll_endpoint_requires_secret_or_admin_and_runs_cycle(client, make_user, monkeypatch):
    student = _token(client, make_user, "cron-student@example.com", "s3cret12", "student")
    admin = _token(client, make_user, "cron-admin@example.com", "s3cret12", "admin")

    assert client.post("/api/ingest/cron").status_code == 403
    assert client.post("/api/ingest/cron", headers=_auth(student)).status_code == 403

    calls = []
    monkeypatch.setattr(
        "finalsay.services.scrape_runtime.run_scheduled_poll_cycle",
        lambda interval, log, force=False: calls.append((interval, force)) or {
            "status": "ok",
            "created": 1,
            "modified": 0,
            "skipped": 2,
            "errors": 0,
        },
    )

    monkeypatch.setenv("FINALSAY_CRON_SECRET", "top-cron-secret")
    from finalsay.config import get_settings

    get_settings.cache_clear()
    try:
        paused = client.post(
            "/api/ingest/cron",
            headers={"X-Cron-Secret": "top-cron-secret"},
        )
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"

        forced = client.post(
            "/api/ingest/cron?force=true",
            headers={"X-Cron-Secret": "top-cron-secret"},
        )
        assert forced.status_code == 200
        assert forced.json()["status"] == "ok"
        assert calls == [(3600, True)]

        admin_res = client.post("/api/ingest/cron?force=true", headers=_auth(admin))
        assert admin_res.status_code == 200
        assert len(calls) == 2
    finally:
        get_settings.cache_clear()


def test_admin_can_onboard_selected_official_portals(client: TestClient, make_user):
    admin = _token(client, make_user, "official-portals-admin@example.com", "s3cret12", "admin")
    sources = [
        ("vtu", "vtu_examination", "https://vtu.ac.in/category/examination/"),
        ("university-of-delhi", "du_examination", "https://exam.du.ac.in/exam/index.php/notifications"),
        ("university-of-mumbai", "mumbai_circulars", "https://mu.ac.in/circular.php"),
    ]
    for slug, scrape_type, source_url in sources:
        response = client.post(
            "/api/ingest/sources",
            json={
                "name": slug,
                "slug": slug,
                "source_url": source_url,
                "scrape_type": scrape_type,
                "scrape_enabled": True,
            },
            headers=_auth(admin),
        )
        assert response.status_code == 201, response.text
        assert response.json()["scrape_enabled"] is True

    rejected = client.post(
        "/api/ingest/sources",
        json={
            "name": "Unapproved",
            "slug": "unapproved",
            "source_url": "https://example.com/notices",
            "scrape_type": "vtu_examination",
        },
        headers=_auth(admin),
    )
    assert rejected.status_code == 422


def test_source_listing_reports_latest_success_and_admin_can_disable_source(
    client: TestClient, make_user, db_session
):
    admin = _token(client, make_user, "source-status-admin@example.com", "s3cret12", "admin")
    institution = Institution(
        name="Status University", slug="status-university",
        source_url="https://vtu.ac.in/category/examination/",
        scrape_type="vtu_examination", active=True, scrape_enabled=True,
    )
    db_session.add(institution)
    db_session.flush()
    db_session.add_all([
        ScrapeRun(
            institution_id=institution.id, status="ok", found=7, created=2,
            modified=1, unchanged=4, completed_at=datetime(2026, 11, 1),
        ),
        ScrapeRun(
            institution_id=institution.id, status="error", found=0, created=0,
            modified=0, unchanged=0, error="site unavailable",
            completed_at=datetime(2026, 11, 2),
        ),
    ])
    db_session.add_all([
        Notice(
            institution_id=institution.id, kind="official", extraction_quality="extracted",
            is_current=True,
        ),
        Notice(
            institution_id=institution.id, kind="official", extraction_quality="listing_only",
            is_current=True,
        ),
        Notice(
            institution_id=institution.id, kind="official", extraction_quality="unknown",
            is_current=True,
        ),
        Notice(
            institution_id=institution.id, kind="official", extraction_quality="extracted",
            is_current=False,
        ),
    ])
    db_session.commit()

    legacy_fixture = Institution(
        name="Fictional Legacy Source", slug="fictional-legacy-source",
        scrape_type="fixture", active=True, scrape_enabled=True,
    )
    db_session.add(legacy_fixture)
    db_session.commit()

    listed = client.get("/api/ingest/sources", headers=_auth(admin))
    source = next(row for row in listed.json() if row["slug"] == "status-university")
    assert not any(row["slug"] == "fictional-legacy-source" for row in listed.json())
    assert source["last_successful_fetch"].startswith("2026-11-01")
    assert source["last_successful_created"] == 2
    assert source["last_successful_unchanged"] == 4
    assert source["current_notice_count"] == 3
    assert source["extracted_count"] == 1
    assert source["listing_only_count"] == 1
    assert source["unextractable_count"] == 0
    assert source["unknown_extraction_count"] == 1

    disabled = client.put(
        f"/api/ingest/sources/{institution.id}",
        json={"active": False, "scrape_enabled": False},
        headers=_auth(admin),
    )
    assert disabled.status_code == 200
    assert disabled.json()["active"] is False
    assert disabled.json()["scrape_enabled"] is False


def test_manual_poll_returns_conflict_if_a_poll_is_already_running(client: TestClient, make_user):
    from finalsay.services.scrape_runtime import acquire_scrape_slot, release_scrape_slot

    token = _token(client, make_user, "busy-poll-admin@example.com", "s3cret12", "admin")
    assert acquire_scrape_slot()
    try:
        response = client.post("/api/ingest/fetch", headers=_auth(token))
    finally:
        release_scrape_slot()
    assert response.status_code == 409


def test_manual_fetch_clears_stale_schedule_error_and_fetch_start_runs_async(
    client: TestClient, make_user, db_session, monkeypatch
):
    from finalsay.models import ScrapeScheduleState

    admin = _token(client, make_user, "schedule-sync-admin@example.com", "s3cret12", "admin")
    db_session.add(
        ScrapeScheduleState(
            id=1,
            status="partial",
            last_error="stale error from old run",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        "finalsay.services.ingestion.fetch_all",
        lambda _db, **_kw: {
            "created": 1,
            "modified": 0,
            "skipped": 2,
            "removed": 0,
            "errors": 0,
            "institutions": [{"slug": "thapar", "name": "Thapar", "status": "ok", "error": None}],
        },
    )
    res = client.post("/api/ingest/fetch", headers=_auth(admin))
    assert res.status_code == 200, res.text

    sched = client.get("/api/ingest/schedule", headers=_auth(admin))
    assert sched.status_code == 200
    assert sched.json()["status"] == "ok"
    assert sched.json()["last_error"] is None
    assert sched.json()["last_completed_at"] is not None

    monkeypatch.setattr(
        "finalsay.services.scrape_runtime.start_background_scrape",
        lambda _interval, _logger: True,
    )
    started = client.post("/api/ingest/fetch/start", headers=_auth(admin))
    assert started.status_code == 202
    assert started.json()["started"] is True


def test_issuer_publish_creates_official(client: TestClient, make_user):
    admin = _token(client, make_user, "admin4@example.com", "s3cret12", "admin")
    source = client.post(
        "/api/ingest/sources",
        json={
            "name": "Issuer Uni",
            "slug": "issuer-uni",
            "source_url": "https://vtu.ac.in/category/examination/",
            "scrape_type": "vtu_examination",
        },
        headers=_auth(admin),
    )
    assert source.status_code == 201, source.text

    issuer = _token(client, make_user, "issuer1@example.com", "s3cret12", "issuer")
    grant = client.post(
        "/api/issuer-memberships",
        json={"issuer_email": "issuer1@example.com", "institution_id": source.json()["id"]},
        headers=_auth(admin),
    )
    assert grant.status_code == 201, grant.text
    resp = client.post(
        "/api/issuer/publish",
        json={
            "institution_slug": "issuer-uni",
            "text": "Issued by: Issuer Uni\nSubject: Holiday\nDate: 5 May\nCampus closed on 5 May.",
        },
        headers=_auth(issuer),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["kind"] == "official"
    assert body["title"] == "Holiday"
    assert body["redacted_text"]
    assert body["sha256"]
    assert body["source_url"] is None

    # A student cannot publish.
    student = _token(client, make_user, "stud6@example.com", "s3cret12", "student")
    forbidden = client.post(
        "/api/issuer/publish",
        json={"institution_slug": "issuer-uni", "text": "x"},
        headers=_auth(student),
    )
    assert forbidden.status_code == 403


def test_issuer_grant_scopes_publishing_and_admin_can_revoke(client: TestClient, make_user):
    admin = _token(client, make_user, "grant-admin@example.com", "s3cret12", "admin")
    source = client.post(
        "/api/ingest/sources",
        json={
            "name": "Scoped Uni",
            "slug": "scoped-uni",
            "source_url": "https://vtu.ac.in/category/examination/",
            "scrape_type": "vtu_examination",
        },
        headers=_auth(admin),
    )
    issuer = _token(client, make_user, "scoped-issuer@example.com", "s3cret12", "issuer")
    student = _token(client, make_user, "grant-student@example.com", "s3cret12", "student")
    institution_id = source.json()["id"]

    forbidden_grant = client.post(
        "/api/issuer-memberships",
        json={"issuer_email": "scoped-issuer@example.com", "institution_id": institution_id},
        headers=_auth(student),
    )
    assert forbidden_grant.status_code == 403

    denied = client.post(
        "/api/issuer/publish",
        json={"institution_id": institution_id, "text": "Subject: Restricted\nTest notice."},
        headers=_auth(issuer),
    )
    assert denied.status_code == 403

    grant = client.post(
        "/api/issuer-memberships",
        json={"issuer_email": "scoped-issuer@example.com", "institution_id": institution_id},
        headers=_auth(admin),
    )
    assert grant.status_code == 201
    assert client.get("/api/issuer/institutions", headers=_auth(issuer)).json()[0]["id"] == institution_id
    assert client.post(
        "/api/issuer/publish",
        json={"institution_id": institution_id, "text": "Subject: Allowed\nTest notice."},
        headers=_auth(issuer),
    ).status_code == 201

    revoked = client.delete(
        f"/api/issuer-memberships/{grant.json()['user_id']}/{institution_id}",
        headers=_auth(admin),
    )
    assert revoked.status_code == 204
    denied_again = client.post(
        "/api/issuer/publish",
        json={"institution_id": institution_id, "text": "Subject: Revoked\nTest notice."},
        headers=_auth(issuer),
    )
    assert denied_again.status_code == 403


# --- Retention / redaction-before-storage (scope note Â§1, Â§6; GC-5, R2.4-R2.8) ---

# Original PII strings that MUST never survive into persisted storage.
_PII_ORIGINALS = (
    "jane.smith@northgate.edu",  # email
    "555 2671",  # phone fragment
    "21CS0456",  # roll / registration number
    "Jane Smith",  # honorific name
    "Robert Brown",  # labelled name
)
_REDACTION_MASKS = (
    "[REDACTED_EMAIL]",
    "[REDACTED_PHONE]",
    "[REDACTED_ID]",
    "[REDACTED_NAME]",
)
_PII_TEXT = (
    "Office of the Registrar\n"
    "Attention: all first-year students\n"
    "The mid-term exam is postponed to 22 Sept 2024.\n"
    "Contact Dr. Jane Smith at jane.smith@northgate.edu or +1 415 555 2671.\n"
    "Roll number 21CS0456 must re-register.\n"
    "Name: Robert Brown\n"
)


def test_persisted_submission_holds_only_redacted_text_no_unredacted_original(db_session):
    """Behavioral proof of the retention policy: after actually persisting a notice
    ingested from PII-containing text and re-reading it from the DB, the stored
    redacted_text and every stored NoticeField value must contain the redaction
    masks and NOT the original PII, and no persisted attribute may hold the
    unredacted original. This test would FAIL if an unredacted original were ever
    stored.
    """
    created = ingestion.create_submission(db_session, text=_PII_TEXT)
    db_session.commit()
    notice_id = created.id

    # Expunge everything so the assertions run against a fresh DB read, not the
    # in-memory object we just built.
    db_session.expunge_all()

    notice = db_session.get(Notice, notice_id)
    assert notice is not None

    # redacted_text is the persisted text and carries masks, not the PII.
    assert notice.redacted_text
    for original in _PII_ORIGINALS:
        assert original not in notice.redacted_text
    assert any(mask in notice.redacted_text for mask in _REDACTION_MASKS)

    # No persisted column/attribute on the Notice holds the unredacted original.
    # (Structural guarantee: there is no unredacted-original column.) Scan every
    # persisted string attribute and the raw DB columns to be certain.
    persisted_strings = [
        value for value in vars(notice).values() if isinstance(value, str)
    ]
    for value in persisted_strings:
        for original in _PII_ORIGINALS:
            assert original not in value, (
                f"unredacted PII {original!r} leaked into a persisted Notice attribute"
            )
    column_names = {c.name for c in Notice.__table__.columns}
    assert not any(
        "unredact" in name or name in {"raw_text", "original_text", "original"}
        for name in column_names
    ), "Notice table must not have an unredacted-original column"

    # Every stored NoticeField value is redacted too (fields parsed from redacted
    # text), so no identifier leaks through the structured extraction.
    fields = db_session.query(NoticeField).filter(NoticeField.notice_id == notice_id).all()
    assert fields, "expected extracted fields to be persisted"
    for row in fields:
        if row.value:
            for original in _PII_ORIGINALS:
                assert original not in row.value, (
                    f"unredacted PII {original!r} leaked into stored field {row.field_name!r}"
                )


def test_persisted_official_holds_only_redacted_text(db_session):
    """Same retention guarantee via the official upsert path (upsert_official ->
    _apply_extraction / _store_fields), re-read from the DB."""
    institution = ingestion.get_or_create_institution(
        db_session, "northgate", "Northgate University", "https://northgate.edu"
    )
    from finalsay.adapters.base import RawNotice

    raw = RawNotice(
        text=_PII_TEXT,
        source_url="https://northgate.edu/notices/1",
        institution_slug="northgate",
    )
    notice, outcome = ingestion.upsert_official(db_session, raw, institution)
    db_session.commit()
    assert outcome == "created"
    notice_id = notice.id
    db_session.expunge_all()

    reread = db_session.get(Notice, notice_id)
    assert reread is not None and reread.redacted_text
    for original in _PII_ORIGINALS:
        assert original not in reread.redacted_text
        assert original not in (reread.action or "")
        assert original not in (reread.issuer or "")
    assert any(mask in reread.redacted_text for mask in _REDACTION_MASKS)


def test_modified_source_creates_immutable_current_version_chain(db_session):
    from finalsay.adapters.base import RawNotice

    institution = ingestion.get_or_create_institution(
        db_session, "versioned", "Versioned Institute", "https://www.thapar.edu"
    )
    first = RawNotice(
        text="Subject: Examination timetable\nDate: 01 November 2026\nThe exam starts on 15 December 2026.",
        source_url="https://www.thapar.edu/notices/exam.pdf",
        institution_slug="versioned",
        external_id="exam-schedule-1",
        metadata={"title": "Examination timetable"},
    )
    old, outcome = ingestion.upsert_official(db_session, first, institution)
    assert outcome == "created"
    db_session.flush()
    old_id = old.id

    changed = RawNotice(
        text="Subject: Examination timetable\nDate: 01 November 2026\nThe exam starts on 20 December 2026.",
        source_url=first.source_url,
        institution_slug="versioned",
        external_id=first.external_id,
        metadata=first.metadata,
    )
    current, outcome = ingestion.upsert_official(db_session, changed, institution)
    db_session.flush()

    assert outcome == "modified"
    assert current.id != old_id
    assert current.version_no == 2
    assert current.previous_version_id == old_id
    assert current.is_current is True
    assert db_session.get(Notice, old_id).is_current is False
    duplicate, duplicate_outcome = ingestion.upsert_official(db_session, changed, institution)
    assert duplicate.id == current.id
    assert duplicate_outcome == "unchanged"


def test_changed_source_file_hash_versions_even_if_extracted_text_is_identical(db_session):
    institution = ingestion.get_or_create_institution(
        db_session, "binary-version-source", "Binary Version University",
        "https://example.edu/notices",
    )
    raw = RawNotice(
        text="Subject: Examination schedule\nThe exam is on 30 November 2026.",
        source_url="https://example.edu/notices/exam.pdf",
        institution_slug=institution.slug,
        metadata={"title": "Examination schedule", "source_content_sha256": "a" * 64},
    )
    first, outcome = ingestion.upsert_official(db_session, raw, institution)
    assert outcome == "created"
    db_session.flush()

    revised_file = RawNotice(
        text=raw.text,
        source_url=raw.source_url,
        institution_slug=institution.slug,
        metadata={"title": raw.metadata["title"], "source_content_sha256": "b" * 64},
    )
    second, outcome = ingestion.upsert_official(db_session, revised_file, institution)
    assert outcome == "modified"
    assert second.id != first.id
    assert second.version_no == 2
    assert second.previous_version_id == first.id
    assert first.is_current is False
    assert second.is_current is True

    duplicate, outcome = ingestion.upsert_official(db_session, revised_file, institution)
    assert outcome == "unchanged"
    assert duplicate.id == second.id


def test_student_old_notice_finds_revised_notice_published_at_new_url(
    client: TestClient, make_user, db_session
):
    institution = Institution(
        name="Test University",
        slug="new-url-revision-test",
        source_url="https://example.edu/notices",
        scrape_type="vtu_examination",
        active=True,
        scrape_enabled=True,
    )
    db_session.add(institution)
    db_session.flush()

    original = RawNotice(
        text=(
            "Subject: End-Semester Examination Schedule\n"
            "The end-semester examination is scheduled on 30 November 2026."
        ),
        source_url="https://example.edu/notices/exam-schedule.pdf",
        institution_slug=institution.slug,
        external_id="exam-schedule-original",
        metadata={"title": "End-Semester Examination Schedule", "source_date": "01 November 2026"},
    )
    old_official, old_outcome = ingestion.upsert_official(db_session, original, institution)
    assert old_outcome == "created"

    revised = RawNotice(
        text=(
            "Subject: Revised End-Semester Examination Schedule\n"
            "The end-semester examination has been postponed and will now be held on "
            "5 December 2026."
        ),
        source_url="https://example.edu/notices/revised-exam-schedule.pdf",
        institution_slug=institution.slug,
        external_id="exam-schedule-revised",
        metadata={
            "title": "Revised End-Semester Examination Schedule",
            "source_date": "05 November 2026",
        },
    )
    revised_official, revised_outcome = ingestion.upsert_official(db_session, revised, institution)
    assert revised_outcome == "created"
    db_session.commit()

    student_token = _token(
        client, make_user, "revision-student@example.com", "s3cret12", "student"
    )
    selected = client.patch(
        "/api/auth/me/institution",
        json={"institution_id": institution.id},
        headers=_auth(student_token),
    )
    assert selected.status_code == 200, selected.text
    submitted = client.post(
        "/api/ingest/submit",
        data={
            "text": (
                "Subject: End-Semester Examination Schedule\n"
                "The end-semester examination is scheduled on 30 November 2026."
            ),
        },
        headers=_auth(student_token),
    )

    assert submitted.status_code == 200, submitted.text
    result = submitted.json()
    assert result["candidate_id"] == revised_official.id
    assert result["candidate_source_url"] == revised.source_url
    assert result["label"] == "superseded"
    assert result["edge_id"] > 0
    assert "postpon" in result["rationale"].lower()
    db_session.expire_all()
    stored_submission = db_session.get(Notice, result["submission_id"])
    assert stored_submission is not None
    assert stored_submission.institution_id == institution.id


def test_listing_fallback_cannot_downgrade_extracted_current_notice(db_session):
    institution = ingestion.get_or_create_institution(
        db_session, "quality-source", "Quality Source University", "https://example.edu"
    )
    source_url = "https://example.edu/notices/exam.pdf"
    source_key = "exam-schedule-2026"
    rich = RawNotice(
        text=(
            "Issued by: Quality Source University\n"
            "Subject: Revised examination timetable\n"
            "The odd-semester examinations start on 15 December 2026."
        ),
        source_url=source_url,
        institution_slug="quality-source",
        external_id=source_key,
        metadata={"title": "Revised examination timetable", "extraction_quality": "extracted"},
    )
    original, outcome = ingestion.upsert_official(db_session, rich, institution)
    assert outcome == "created"
    assert original.extraction_quality == "extracted"
    db_session.flush()
    original_id = original.id
    original_text = original.redacted_text

    fallback = RawNotice(
        text=(
            "Issued by: Quality Source University\n"
            "Subject: Revised examination timetable\n"
            "Official listing: Revised examination timetable"
        ),
        source_url=source_url,
        institution_slug="quality-source",
        external_id=source_key,
        metadata={"title": "Revised examination timetable", "extraction_quality": "listing_only"},
    )
    retained, outcome = ingestion.upsert_official(db_session, fallback, institution)
    assert outcome == "unchanged"
    assert retained.id == original_id
    assert retained.redacted_text == original_text
    assert retained.extraction_quality == "extracted"
    assert db_session.query(Notice).filter(Notice.source_key == source_key).count() == 1

    revised = RawNotice(
        text=(
            "Issued by: Quality Source University\n"
            "Subject: Revised examination timetable\n"
            "The odd-semester examinations now start on 20 December 2026."
        ),
        source_url=source_url,
        institution_slug="quality-source",
        external_id=source_key,
        metadata={"title": "Revised examination timetable", "extraction_quality": "extracted"},
    )
    new_current, outcome = ingestion.upsert_official(db_session, revised, institution)
    assert outcome == "modified"
    assert new_current.version_no == 2
    assert new_current.previous_version_id == original_id
    assert new_current.extraction_quality == "extracted"


def test_submit_empty_text_with_file_and_delete_source_with_notices(client, make_user, db_session, monkeypatch):
    inst = Institution(name="Delete Guard University", slug="delete-guard-u", active=True)
    db_session.add(inst)
    db_session.flush()
    notice = Notice(
        kind="official",
        institution_id=inst.id,
        title="Official exam notice",
        redacted_text="Examination starts on 12 December 2026.",
        extraction_quality="extracted",
    )
    db_session.add(notice)
    db_session.commit()

    student_token = _token(client, make_user, "upload-empty-txt@example.com", "secret123", "student")
    student_user = db_session.query(User).filter(User.email == "upload-empty-txt@example.com").one()
    student_user.institution_id = inst.id
    db_session.commit()
    admin_token = _token(client, make_user, "del-guard-admin@example.com", "secret123", "admin")

    monkeypatch.setattr(
        "finalsay.services.extraction.text_from_pdf",
        lambda _data: "Official exam notice: Examination starts on 12 December 2026.",
    )
    res_upload = client.post(
        "/api/ingest/submit",
        data={"text": "", "institution_id": str(inst.id)},
        files={"file": ("notice.pdf", b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF", "application/pdf")},
        headers=_auth(student_token),
    )
    assert res_upload.status_code == 200, res_upload.text

    # Null scrape_type in update_source returns 422 instead of DB IntegrityError.
    bad_update = client.put(
        f"/api/ingest/sources/{inst.id}",
        json={"scrape_type": None},
        headers=_auth(admin_token),
    )
    assert bad_update.status_code == 422

    # Deleting source with existing notices deactivates instead of FK failure.
    deleted = client.delete(f"/api/ingest/sources/{inst.id}", headers=_auth(admin_token))
    assert deleted.status_code == 200
    assert deleted.json()["status"] == "deactivated"


def test_source_and_notice_schemas_reject_non_http_urls(client: TestClient, make_user):
    import pytest
    from pydantic import ValidationError

    from finalsay.schemas import (
        AdminOfficialNoticeRevision,
        AdminOfficialNoticeWrite,
        InstitutionCreate,
        IssuerPublishRequest,
    )

    admin = _token(client, make_user, "url-sec-admin@example.com", "s3cret12", "admin")
    resp = client.post(
        "/api/ingest/sources",
        json={
            "name": "XSS College",
            "slug": "xss-college",
            "source_url": "javascript:alert(1)",
            "scrape_type": "generic_html",
        },
        headers=_auth(admin),
    )
    assert resp.status_code == 422

    for bad_url in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "vbscript:msgbox(1)"):
        with pytest.raises(ValidationError):
            InstitutionCreate(name="Bad", slug="bad-u", source_url=bad_url, scrape_type="generic_html")
        with pytest.raises(ValidationError):
            AdminOfficialNoticeWrite(institution_id=1, title="Notice", text="Body text", source_url=bad_url)
        with pytest.raises(ValidationError):
            AdminOfficialNoticeRevision(title="Notice", text="Body text", source_url=bad_url)
        with pytest.raises(ValidationError):
            IssuerPublishRequest(title="Notice", text="Body text", source_url=bad_url)


def test_submit_rejects_spoofed_pdf_magic_bytes(client: TestClient, make_user, db_session):
    inst = Institution(name="PDF Header University", slug="pdf-header-u", active=True)
    db_session.add(inst)
    db_session.flush()
    db_session.add(
        Notice(kind="official", institution_id=inst.id, title="Official", redacted_text="Semester dates.", extraction_quality="extracted")
    )
    db_session.commit()
    student = _token(client, make_user, "pdf-magic@example.com", "s3cret12", "student")
    client.patch("/api/auth/me/institution", json={"institution_id": inst.id}, headers=_auth(student))

    resp = client.post(
        "/api/ingest/submit",
        files={"file": ("spoofed.pdf", b"<html><script>alert(1)</script></html>", "application/pdf")},
        headers=_auth(student),
    )
    assert resp.status_code == 422, resp.text
    assert "PDF" in resp.json()["detail"]
    assert db_session.query(Notice).filter(Notice.kind == "submission").count() == 0


def test_duplicate_student_submission_sets_duplicate_id_and_audit_signals(
    client: TestClient, make_user, db_session
):
    inst = Institution(name="Dup Audit University", slug="dup-audit-u", active=True)
    db_session.add(inst)
    db_session.flush()
    db_session.add(
        Notice(
            kind="official",
            institution_id=inst.id,
            title="Hostel fee payment schedule",
            redacted_text=(
                "Issued by: Registrar\n"
                "Ref No: REG/2026/44\n"
                "Dated: 12 November 2026\n"
                "All undergraduate hostellers must pay hostel fees by 25 November 2026."
            ),
            extraction_quality="extracted",
        )
    )
    db_session.commit()
    student = _token(client, make_user, "dup-audit@example.com", "s3cret12", "student")
    client.patch("/api/auth/me/institution", json={"institution_id": inst.id}, headers=_auth(student))

    payload = (
        "Issued by: Registrar\n"
        "Ref No: REG/2026/44\n"
        "Dated: 12 November 2026\n"
        "All undergraduate hostellers must pay hostel fees by 25 November 2026."
    )
    first = client.post("/api/ingest/submit", data={"text": payload}, headers=_auth(student))
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["duplicate_submission_id"] is None
    assert first_body["verification_status"] == "Verified / Likely Genuine"

    second = client.post("/api/ingest/submit", data={"text": payload}, headers=_auth(student))
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["duplicate_submission_id"] == first_body["submission_id"]
    assert any(
        f"submission #{first_body['submission_id']}" in item.lower()
        for item in second_body["evidence"]
    )

    persisted = client.get(
        f"/api/ingest/submissions/{second_body['submission_id']}/result",
        headers=_auth(student),
    )
    assert persisted.status_code == 200, persisted.text
    assert persisted.json()["duplicate_submission_id"] == first_body["submission_id"]


def test_upsert_official_does_not_reversion_when_extracted_fields_hit_clip_limit(db_session):
    inst = ingestion.get_or_create_institution(
        db_session, "clip-dedupe-u", "Clip Dedupe University", "https://custom.edu/notices"
    )
    long_deadline = "30 May 2026 " + ("extended for elective allotment submission " * 3)
    raw = RawNotice(
        text=(
            "Issued by: Clip Dedupe University\n"
            "Subject: Department Elective Choice Notice\n"
            f"Deadline: {long_deadline}\n"
            "Please complete your choices on the academic portal."
        ),
        source_url="https://custom.edu/notices",
        institution_slug="clip-dedupe-u",
        external_id="clip-1",
        metadata={"title": "Department Elective Choice Notice", "extraction_quality": "listing_only"},
    )
    first, outcome1 = ingestion.upsert_official(db_session, raw, inst)
    db_session.commit()
    second, outcome2 = ingestion.upsert_official(db_session, raw, inst)
    db_session.commit()

    assert outcome1 == "created"
    assert outcome2 == "unchanged"
    assert first.id == second.id
    assert first.version_no == 1


def test_source_listing_exposes_latest_notice_date_without_live_scrape_run(
    client: TestClient, make_user, db_session
):
    admin = _token(client, make_user, "corpus-source-admin@example.com", "s3cret12", "admin")
    inst = Institution(
        name="Seeded Official University",
        slug="seeded-official-uni",
        source_url="https://vtu.ac.in/category/examination/",
        scrape_type="vtu_examination",
        active=True,
        scrape_enabled=True,
    )
    db_session.add(inst)
    db_session.flush()
    db_session.add(
        Notice(
            institution_id=inst.id,
            kind="official",
            title="Seeded Circular",
            redacted_text="Seeded circular body dated 02 December 2026.",
            extraction_quality="extracted",
            is_current=True,
            created_at=datetime(2026, 12, 2, 6, 0, 0),
        )
    )
    db_session.commit()

    listed = client.get("/api/ingest/sources", headers=_auth(admin))
    assert listed.status_code == 200
    row = next(item for item in listed.json() if item["slug"] == "seeded-official-uni")
    assert row["last_successful_fetch"] is None
    assert row["latest_notice_created_at"].startswith("2026-12-02T06:00:00")
    assert row["current_notice_count"] == 1
