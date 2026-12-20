"""Phase 2 deployment, reliability, and configuration tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

import numpy as np
from fastapi.testclient import TestClient

from finalsay.config import Settings
from finalsay.models import Institution, ScrapeRun


def test_bicep_finalsay_env_vars_map_to_settings():
    bicep_path = Path(__file__).resolve().parents[3] / "infra" / "azure" / "main.bicep"
    text = bicep_path.read_text(encoding="utf-8")
    names = sorted(set(re.findall(r"FINALSAY_[A-Z0-9_]+", text)))
    assert names, "Expected FINALSAY_* variables in infra/azure/main.bicep"
    assert "FINALSAY_AZURE_STORAGE_CONNECTION_STRING" not in names
    assert "FINALSAY_AZURE_STORAGE_CONTAINER" not in names
    assert "FINALSAY_AZURE_BLOB_CONNECTION_STRING" in names
    assert "FINALSAY_AZURE_BLOB_CONTAINER" in names

    allowed_extra = {"FINALSAY_RELEASE_SHA"}
    settings_fields = set(Settings.model_fields.keys())
    for name in names:
        if name in allowed_extra:
            continue
        field_name = name.removeprefix("FINALSAY_").lower()
        assert field_name in settings_fields, f"{name} in main.bicep does not map to Settings.{field_name}"


def test_health_details_and_auth_capabilities_report_email_delivery(client: TestClient, monkeypatch):
    monkeypatch.setenv("FINALSAY_SMTP_HOST", "")
    from finalsay.config import get_settings

    get_settings.cache_clear()
    try:
        cap = client.get("/api/auth/capabilities")
        assert cap.status_code == 200
        assert cap.json()["email_delivery_configured"] is False

        details = client.get("/api/health/details")
        assert details.status_code == 200
        payload = details.json()
        assert payload["email_delivery_configured"] is False
        assert payload["email_delivery_status"] == "email delivery not configured"
    finally:
        get_settings.cache_clear()


def test_institutions_endpoint_reports_last_successful_sync_and_stale(client: TestClient, db_session):
    fresh_inst = Institution(
        name="Fresh Sync Univ",
        slug="fresh-sync-u",
        source_url="https://fresh.example.edu/notices",
        scrape_type="html_links",
        active=True,
    )
    stale_inst = Institution(
        name="Stale Sync Univ",
        slug="stale-sync-u",
        source_url="https://stale.example.edu/notices",
        scrape_type="html_links",
        active=True,
    )
    db_session.add_all([fresh_inst, stale_inst])
    db_session.flush()

    now = datetime.now(timezone.utc)
    db_session.add_all([
        ScrapeRun(
            institution_id=fresh_inst.id,
            status="ok",
            found=5,
            created=1,
            modified=0,
            unchanged=4,
            started_at=now - timedelta(minutes=10),
            completed_at=now - timedelta(minutes=9),
        ),
        ScrapeRun(
            institution_id=stale_inst.id,
            status="ok",
            found=3,
            created=0,
            modified=0,
            unchanged=3,
            started_at=now - timedelta(hours=30),
            completed_at=now - timedelta(hours=30),
        ),
    ])
    db_session.commit()

    resp = client.get("/api/institutions")
    assert resp.status_code == 200
    by_name = {item["name"]: item for item in resp.json()}
    assert by_name["Fresh Sync Univ"]["is_stale"] is False
    assert by_name["Fresh Sync Univ"]["last_successful_sync_at"] is not None
    assert by_name["Stale Sync Univ"]["is_stale"] is True
    assert by_name["Stale Sync Univ"]["last_successful_sync_at"] is not None


def test_semantic_disk_embedding_cache_persists_across_instances(tmp_path, monkeypatch):
    from finalsay.models_iface.semantic_model import SemanticComparisonModel

    monkeypatch.setenv("FINALSAY_EMBEDDING_CACHE_DIR", str(tmp_path))
    calls = {"embed": 0}

    m1 = SemanticComparisonModel(embedding_model="test/mini-embed")

    def _fake_embed(texts):
        calls["embed"] += len(texts)
        return np.ones((len(texts), 4), dtype=np.float32)

    m1.embed = _fake_embed  # type: ignore[method-assign]
    v1 = m1._official_vectors([], ["Notice A", "Notice B"])
    assert v1.shape == (2, 4)
    assert calls["embed"] == 2

    m2 = SemanticComparisonModel(embedding_model="test/mini-embed")
    m2.embed = lambda _texts: (_ for _ in ()).throw(AssertionError("should load from disk cache"))  # type: ignore[method-assign]
    v2 = m2._official_vectors([], ["Notice A", "Notice B"])
    assert v2.shape == (2, 4)
    assert np.allclose(v1, v2)


def test_all_workflow_yaml_files_parse_cleanly():
    import yaml

    workflows_dir = Path(__file__).resolve().parents[3] / ".github" / "workflows"
    files = sorted(workflows_dir.glob("*.yml"))
    assert len(files) >= 4
    for path in files:
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), f"Workflow {path.name} did not parse into a mapping"


def test_check_cron_poll_response_helper(monkeypatch):
    import importlib.util
    import io

    script_path = Path(__file__).resolve().parents[3] / "scripts" / "check-cron-poll-response.py"
    spec = importlib.util.spec_from_file_location("check_cron_poll_response", script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
    assert mod.validate_cron_payload(
        {"status": "ok", "checked_sources": 3, "last_success_at": "2026-12-16T11:55:00Z"},
        max_age_seconds=3600,
        now_utc=now,
    ) == []
    assert mod.validate_cron_payload(
        {"status": "not_due", "last_success_at": "2026-12-16T11:40:00Z"},
        max_age_seconds=3600,
        now_utc=now,
    ) == []
    assert mod.validate_cron_payload(
        {"status": "busy", "last_success_at": "2026-12-16T11:50:00Z"},
        max_age_seconds=3600,
        now_utc=now,
    ) == []

    # Reject zero sources, partial degradation, missing freshness, future clock skew, and errors
    assert mod.validate_cron_payload({"status": "ok", "checked_sources": 0, "last_success_at": "2026-12-16T11:55:00Z"}, now_utc=now)
    assert mod.validate_cron_payload({"status": "partial", "errors": 1, "failed_sources": ["vtu"], "last_success_at": "2026-12-16T11:55:00Z"}, max_age_seconds=3600, now_utc=now)
    assert mod.validate_cron_payload({"status": "ok", "last_success_at": "2026-12-16T14:00:00Z"}, max_age_seconds=3600, now_utc=now)
    assert mod.validate_cron_payload({"status": "ok", "last_success_at": None}, now_utc=now)
    assert mod.validate_cron_payload({"status": "error"}, now_utc=now)
    assert mod.validate_cron_payload({"status": "paused"}, now_utc=now)
    assert mod.validate_cron_payload({"status": "ok", "last_success_at": "2026-12-15T00:00:00Z"}, max_age_seconds=3600, now_utc=now)

    monkeypatch.setattr("sys.stdin", io.StringIO("not-json"))
    assert mod.main(["--max-age-seconds", "3600"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO('{"status": "ok", "checked_sources": 2, "last_success_at": "2026-12-16T11:59:00Z"}'))
    assert mod.main([]) == 0

    # Allow explicitly degraded AS8075-blocked sources when last_completed_at is fresh
    assert mod.validate_cron_payload(
        {
            "status": "not_due",
            "failed_sources": ["university-of-delhi"],
            "last_success_at": None,
            "last_completed_at": "2026-12-16T11:55:00Z",
        },
        max_age_seconds=5400,
        now_utc=now,
        allow_degraded_slugs={"university-of-delhi"},
    ) == []
    assert mod.validate_cron_payload(
        {
            "status": "partial",
            "checked_sources": 2,
            "last_completed_at": "2026-12-16T11:55:00Z",
            "errors": 0,
            "failed_sources": ["university-of-delhi"],
            "last_success_at": None,
        },
        max_age_seconds=5400,
        now_utc=now,
        allow_degraded_slugs={"university-of-delhi"},
    ) == []
    assert mod.validate_cron_payload(
        {
            "status": "partial",
            "failed_sources": ["university-of-delhi", "vtu"],
            "last_success_at": None,
            "last_completed_at": "2026-12-16T11:55:00Z",
        },
        max_age_seconds=5400,
        now_utc=now,
        allow_degraded_slugs={"university-of-delhi"},
    )


def test_verify_deploy_gate_validator():
    import importlib.util

    script_path = Path(__file__).resolve().parents[3] / "scripts" / "verify-deploy-gate.py"
    spec = importlib.util.spec_from_file_location("verify_deploy_gate", script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    assert mod.validate_deploy_gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={
            "status": "ok",
            "available": True,
            "model": "semantic",
            "cached": True,
            "loaded": True,
            "embedding_cached": True,
            "nli_cached": True,
            "inference_verified": True,
            "release_sha": "abc",
        },
        expected_sha="abc",
        require_semantic=True,
    ) == []
    assert mod.validate_deploy_gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={"status": "ok", "available": True, "model": "mock", "cached": True, "release_sha": "abc"},
        expected_sha="abc",
        require_semantic=True,
    )
    assert mod.validate_deploy_gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={
            "status": "ok",
            "available": True,
            "model": "semantic",
            "cached": True,
            "loaded": True,
            "embedding_cached": True,
            "nli_cached": True,
            "inference_verified": False,
            "release_sha": "abc",
        },
        expected_sha="abc",
        require_semantic=True,
    )


def test_azure_blob_storage_paths(monkeypatch):
    import sys
    import types
    from finalsay.config import get_settings
    from finalsay.services import azure_storage

    class _FakeContentSettings:
        def __init__(self, *, content_type: str):
            self.content_type = content_type

    fake_blob_mod = types.SimpleNamespace(
        BlobServiceClient=object,
        ContentSettings=_FakeContentSettings,
    )
    fake_storage_mod = types.SimpleNamespace(blob=fake_blob_mod)
    fake_azure_mod = types.SimpleNamespace(storage=fake_storage_mod)
    monkeypatch.setitem(sys.modules, "azure", fake_azure_mod)
    monkeypatch.setitem(sys.modules, "azure.storage", fake_storage_mod)
    monkeypatch.setitem(sys.modules, "azure.storage.blob", fake_blob_mod)

    monkeypatch.setenv("FINALSAY_OFFLINE", "false")
    monkeypatch.setenv("FINALSAY_AZURE_BLOB_CONNECTION_STRING", "")
    get_settings.cache_clear()
    try:
        assert (
            azure_storage.upload_submission_artifact(
                submission_id=1, sha256_hex="abc", content_type="application/pdf", payload=b"%PDF-1.4"
            )
            is None
        )

        monkeypatch.setenv("FINALSAY_AZURE_BLOB_CONNECTION_STRING", "DefaultEndpointsProtocol=https;AccountName=a;AccountKey=b;")
        get_settings.cache_clear()

        uploaded = {}

        class _FakeContainer:
            def upload_blob(self, *, name, data, overwrite=True, **kwargs):
                uploaded["name"] = name
                uploaded["data"] = data
                uploaded["overwrite"] = overwrite

        monkeypatch.setattr(azure_storage, "_get_container_client", lambda *_a, **_kw: _FakeContainer())
        blob_name = azure_storage.upload_submission_artifact(
            submission_id=7, sha256_hex="deadbeef", content_type="application/pdf", payload=b"%PDF-1.4"
        )
        assert blob_name == "submissions/7/deadbeef.pdf"
        assert uploaded["data"] == b"%PDF-1.4"

        def _broken(*_a, **_kw):
            raise RuntimeError("network outage")

        monkeypatch.setattr(azure_storage, "_get_container_client", _broken)
        assert (
            azure_storage.upload_submission_artifact(
                submission_id=8, sha256_hex="deadbeef", content_type="image/png", payload=b"\x89PNG\r\n\x1a\n"
            )
            is None
        )
    finally:
        get_settings.cache_clear()
