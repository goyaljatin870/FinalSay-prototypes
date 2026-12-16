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
