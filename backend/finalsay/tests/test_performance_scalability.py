"""Phase 4 performance, query-count, GZip, index, and concurrency regression tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import event, inspect

from finalsay.db import engine
from finalsay.models import Institution, Notice


def _login(client, email: str, password: str) -> str:
    res = client.post("/api/auth/login", data={"username": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def test_query_counts_stay_bounded_and_sources_are_constant_time(client, db_session):
    institutions = [
        Institution(
            name=f"Scale Univ {idx}",
            slug=f"scale-u-{idx}",
            scrape_type="thapar_html",
            scrape_enabled=(idx % 2 == 0),
            active=True,
        )
        for idx in range(25)
    ]
    db_session.add_all(institutions)
    db_session.flush()
    db_session.add_all(
        [
            Notice(
                institution_id=institutions[i % 25].id,
                kind="official",
                title=f"Scale Notice {i}",
                redacted_text=f"Scale test circular body {i} scheduled on 15 December 2026.",
                extraction_quality="extracted",
                admin_status="flagged" if i % 10 == 0 else "active",
            )
            for i in range(60)
        ]
    )
    db_session.commit()

    admin_headers = {"Authorization": f"Bearer {_login(client, 'admin@finalsay.local', 'AdminPass12345678!')}"}

    executed: list[str] = []

    def _capture(_conn, _cursor, stmt, _params, _ctx, _many):
        executed.append(stmt)

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        executed.clear()
        stats_res = client.get("/api/admin/stats", headers=admin_headers)
        assert stats_res.status_code == 200
        assert len(executed) <= 7
        stats = stats_res.json()
        assert stats["active_sources"] == 25
        assert stats["total_official_notices"] == 60
        assert stats["flagged_official_notices"] == 6

        executed.clear()
        sources_res = client.get("/api/ingest/sources", headers=admin_headers)
        assert sources_res.status_code == 200
        assert len(sources_res.json()) == 25
        # Constant-time batched queries: 25 sources must NOT issue O(N) queries.
        assert len(executed) <= 7
    finally:
        event.remove(engine, "before_cursor_execute", _capture)


def test_gzip_compression_and_scalability_indexes_and_concurrent_reads(client, db_session):
    inst = Institution(name="Perf GZip Univ", slug="perf-gzip-u", scrape_type="thapar_html", active=True)
    db_session.add(inst)
    db_session.flush()
    db_session.add_all(
        [
            Notice(
                institution_id=inst.id,
                kind="official",
                title=f"Detailed Semester Examination Timetable and Room Allotment Circular #{i}",
                redacted_text=("Detailed schedule text " * 20) + f" item {i}.",
                extraction_quality="extracted",
            )
            for i in range(30)
        ]
    )
    db_session.commit()

    student_headers = {"Authorization": f"Bearer {_login(client, 'student@finalsay.local', 'Student123!')}"}
    assert (
        client.patch(
            "/api/auth/me/institution",
            json={"institution_id": inst.id},
            headers=student_headers,
        ).status_code
        == 200
    )

    # GZipMiddleware shrinks >500B responses cleanly when client accepts gzip.
    gz_res = client.get(
        "/api/notices/student/feed",
        headers={**student_headers, "Accept-Encoding": "gzip"},
    )
    assert gz_res.status_code == 200
    assert gz_res.headers.get("content-encoding") == "gzip"
    assert len(gz_res.json()["items"]) == 20

    # Performance indexes exist on hot lookup tables (dialect-safe lookup avoids SQLite expression-index SAWarning).
    insp = inspect(engine)
    notice_idx = {idx["name"] for idx in insp.get_indexes("notice")}
    scrape_idx = {idx["name"] for idx in insp.get_indexes("scrape_run")}
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            user_idx = {
                row[0]
                for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='user'"
                ).fetchall()
            }
        else:
            user_idx = {
                row[0]
                for row in conn.exec_driver_sql(
                    "SELECT indexname FROM pg_indexes WHERE tablename='user'"
                ).fetchall()
            }
    assert "ix_notice_official_lookup" in notice_idx
    assert "ix_scrape_run_inst_completed" in scrape_idx
    assert "ix_user_role_active" in user_idx
    assert "ix_user_email_lower" in user_idx

    # Concurrent read load (20 parallel requests) completes cleanly with 0 errors.
    def _hit(_idx: int) -> int:
        return client.get("/api/notices/student/feed", headers=student_headers).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(_hit, range(20)))
    assert all(code == 200 for code in statuses)
