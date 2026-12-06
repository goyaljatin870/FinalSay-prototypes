"""API and authorization tests for admin stats, users, bulk notice actions, export, and delete."""

from __future__ import annotations

from fastapi.testclient import TestClient

from finalsay.models import Institution, Notice


def _login(client: TestClient, make_user, email: str, password: str, role: str) -> str:
    if role == "student":
        res = client.post("/api/auth/register", json={"email": email, "password": password})
        assert res.status_code == 201, res.text
    else:
        make_user(email, password, role)
    tok = client.post("/api/auth/login", data={"username": email, "password": password})
    assert tok.status_code == 200, tok.text
    return tok.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_admin_endpoints_enforce_role_and_auth(client: TestClient, make_user):
    student_token = _login(client, make_user, "stud-rbac@example.com", "s3cret12", "student")
    reviewer_token = _login(client, make_user, "rev-rbac@example.com", "s3cret12", "reviewer")
    issuer_token = _login(client, make_user, "iss-rbac@example.com", "s3cret12", "issuer")

    admin_routes = [
        ("GET", "/api/admin/stats", None),
        ("GET", "/api/admin/users", None),
        ("PATCH", "/api/admin/users/1", {"active": False}),
        ("GET", "/api/admin/notices", None),
        ("GET", "/api/admin/notices/export", None),
        ("POST", "/api/admin/notices/bulk-review", {"notice_ids": [1], "status": "flagged"}),
        ("DELETE", "/api/admin/notices/1", None),
    ]
    for method, path, body in admin_routes:
        assert client.request(method, path, json=body).status_code == 401
        for token in (student_token, reviewer_token, issuer_token):
            resp = client.request(method, path, json=body, headers=_auth(token))
            assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}"


def test_admin_stats_and_user_management(client: TestClient, db_session, make_user):
    admin_token = _login(client, make_user, "admin-mgr@example.com", "AdminPass12345678!", "admin")
    student_token = _login(client, make_user, "alice-mgr@example.com", "s3cret12", "student")
    _login(client, make_user, "bob-mgr@example.com", "s3cret12", "student")

    inst = Institution(name="Test Tech", slug="test-tech", scrape_type="generic_html", active=True)
    db_session.add(inst)
    db_session.flush()
    db_session.add(
        Notice(
            kind="official",
            institution_id=inst.id,
            title="Academic calendar",
            redacted_text="Classes begin on 10 Aug 2026.",
            admin_status="active",
        )
    )
    db_session.commit()

    stats = client.get("/api/admin/stats", headers=_auth(admin_token))
    assert stats.status_code == 200
    data = stats.json()
    assert data["total_users"] == 5  # 3 created in test + 2 non-prod demo accounts
    assert data["total_students"] == 3
    assert data["active_users"] == 5
    assert data["total_official_notices"] == 1
    assert data["active_official_notices"] == 1

    # Search + filter users
    filtered = client.get(
        "/api/admin/users",
        params={"q": "alice", "role": "student"},
        headers=_auth(admin_token),
    )
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    alice = filtered.json()["items"][0]

    # Self-lockout / self-demotion protection
    me_id = client.get("/api/auth/me", headers=_auth(admin_token)).json()["id"]
    assert client.patch(
        f"/api/admin/users/{me_id}",
        json={"active": False},
        headers=_auth(admin_token),
    ).status_code == 409
    assert client.patch(
        f"/api/admin/users/{me_id}",
        json={"role": "student"},
        headers=_auth(admin_token),
    ).status_code == 409

    # Nonexistent user -> 404
    assert client.patch(
        "/api/admin/users/999999",
        json={"active": False},
        headers=_auth(admin_token),
    ).status_code == 404

    # Deactivating student revokes both existing tokens and fresh logins
    deact = client.patch(
        f"/api/admin/users/{alice['id']}",
        json={"active": False},
        headers=_auth(admin_token),
    )
    assert deact.status_code == 200
    assert deact.json()["active"] is False
    assert client.get("/api/auth/me", headers=_auth(student_token)).status_code == 401
    assert (
        client.post(
            "/api/auth/login",
            data={"username": "alice-mgr@example.com", "password": "s3cret12"},
        ).status_code
        == 401
    )


def test_admin_notices_sort_bulk_export_and_safe_delete(client: TestClient, db_session, make_user):
    admin_token = _login(client, make_user, "admin-notices@example.com", "AdminPass12345678!", "admin")
    inst = Institution(name="Export Univ", slug="export-univ", scrape_type="generic_html", active=True)
    db_session.add(inst)
    db_session.commit()

    # Create two notices via official API (first creates Merkle root -> referenced by MerkleProof)
    n1 = client.post(
        "/api/admin/notices",
        json={
            "institution_id": inst.id,
            "title": "=CMD|Formula Injection Title",
            "text": "Issued by: Registrar\nSemester exam schedule published.",
        },
        headers=_auth(admin_token),
    )
    assert n1.status_code == 201, n1.text
    n1_id = n1.json()["id"]

    # Insert an unreferenced notice directly for delete test
    standalone = Notice(
        kind="official",
        institution_id=inst.id,
        title="Alpha Notice",
        redacted_text="Standalone official circular.",
        admin_status="active",
    )
    db_session.add(standalone)
    db_session.commit()
    standalone_id = standalone.id

    # Sort title_asc
    listed = client.get(
        "/api/admin/notices",
        params={"sort": "title_asc"},
        headers=_auth(admin_token),
    )
    assert listed.status_code == 200
    titles = [item["title"] for item in listed.json()["items"]]
    assert titles[0] == "=CMD|Formula Injection Title"

    # CSV Export escapes formula characters
    csv_resp = client.get("/api/admin/notices/export", headers=_auth(admin_token))
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "'=CMD|Formula Injection Title" in csv_resp.text

    # Bulk review
    bulk = client.post(
        "/api/admin/notices/bulk-review",
        json={"notice_ids": [n1_id, standalone_id], "status": "flagged", "note": "Verify date"},
        headers=_auth(admin_token),
    )
    assert bulk.status_code == 200
    assert bulk.json()["updated"] == 2

    # Referenced notice (has MerkleProof) rejects delete with 409; unreferenced deletes cleanly
    assert client.delete(f"/api/admin/notices/{n1_id}", headers=_auth(admin_token)).status_code == 409
    assert client.delete(f"/api/admin/notices/{standalone_id}", headers=_auth(admin_token)).status_code == 200
    assert client.delete("/api/admin/notices/999999", headers=_auth(admin_token)).status_code == 404


def test_offline_corpus_import_is_idempotent_and_admin_only(
    client: TestClient, db_session, make_user, tmp_path
):
    import gzip
    import json
    from finalsay.services.restore_seed import seed_official_corpus_if_empty

    inst = Institution(
        name="Thapar Institute",
        slug="thapar-institute",
        scrape_type="thapar_html",
        scrape_enabled=True,
        active=True,
    )
    db_session.add(inst)
    db_session.commit()

    corpus_file = tmp_path / "corpus.json.gz"
    sample = {
        "version": 1,
        "notices": [
            {
                "orig_id": 10,
                "institution_slug": "thapar-institute",
                "title": "Sample Exam Schedule",
                "redacted_text": "Exams begin 10 Dec 2026.",
                "sha256": "abc12345" * 8,
                "source_key": "thapar-1",
                "is_current": True,
                "version_no": 1,
                "fields": [{"field_name": "action", "value": "exam", "confidence": 0.9}],
                "extractions": [],
            }
        ],
        "scrape_progress": [{"institution_slug": "thapar-institute", "backfill_complete": True}],
    }
    with gzip.open(corpus_file, "wb") as fh:
        fh.write(json.dumps(sample).encode("utf-8"))

    first = seed_official_corpus_if_empty(db_session, corpus_path=corpus_file)
    assert first == {"inserted": 1, "skipped": 0}
    # Second call sees official notice exists -> does nothing
    second = seed_official_corpus_if_empty(db_session, corpus_path=corpus_file)
    assert second == {"inserted": 0, "skipped": 0}

    student_token = _login(client, make_user, "corp-stud@example.com", "s3cret12", "student")
    admin_token = _login(client, make_user, "corp-admin@example.com", "AdminPass12345678!", "admin")
    assert client.post("/api/admin/notices/import-corpus", headers=_auth(student_token)).status_code == 403
    res = client.post("/api/admin/notices/import-corpus", headers=_auth(admin_token))
    assert res.status_code == 200
    assert res.json()["inserted"] >= 1
