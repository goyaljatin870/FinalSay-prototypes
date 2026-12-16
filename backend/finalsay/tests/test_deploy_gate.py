"""Tests for unified health probes and the post-deploy verification gate."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from finalsay.config import Settings
from finalsay.main import create_app


def _load_gate_module():
    gate_path = Path(__file__).resolve().parents[3] / "scripts" / "verify-deploy-gate.py"
    spec = importlib.util.spec_from_file_location("verify_deploy_gate", gate_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_health_ml_and_details_report_typed_fields_without_leaking_paths(client):
    ml = client.get("/api/health/ml")
    assert ml.status_code == 200
    ml_data = ml.json()
    assert ml_data["status"] == "ok"
    assert ml_data["model"] in {"mock", "semantic", "hf"}
    assert isinstance(ml_data["available"], bool)
    assert "cached" in ml_data
    assert "loaded" in ml_data
    assert "release_sha" in ml_data

    details = client.get("/api/health/details")
    assert details.status_code == 200
    data = details.json()
    assert data["database"] == "ok"
    assert isinstance(data["ocr_available"], bool)
    assert "ocr_tesseract_available" not in data
    assert "scheduler_interval_seconds" in data


def test_health_details_requires_admin_in_production(client, monkeypatch):
    from finalsay.config import get_settings

    monkeypatch.setattr(get_settings(), "environment", "production")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health/ready").status_code == 200
    assert client.get("/api/health/details").status_code == 401

    student_token = client.post(
        "/api/auth/login",
        data={"username": "student@finalsay.local", "password": "Student123!"},
    ).json()["access_token"]
    assert (
        client.get(
            "/api/health/details",
            headers={"Authorization": f"Bearer {student_token}"},
        ).status_code
        == 403
    )

    admin_token = client.post(
        "/api/auth/login",
        data={"username": "admin@finalsay.local", "password": "AdminPass12345678!"},
    ).json()["access_token"]
    ok = client.get(
        "/api/health/details",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert ok.status_code == 200
    assert ok.json()["environment"] == "production"


def test_deploy_gate_rejects_mock_wrong_sha_and_uncached_semantic():
    gate = _load_gate_module()

    # Exact baseline live green-DB + development/mock response must fail --require-semantic
    errors = gate.validate_deploy_gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={
            "status": "ok",
            "model": "mock",
            "loaded": False,
            "available": True,
            "release_sha": "102f4f0",
        },
        expected_sha="102f4f0",
        require_semantic=True,
    )
    assert any("expected 'semantic'" in err for err in errors)

    # Wrong release_sha must fail
    errors_sha = gate.validate_deploy_gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={
            "status": "ok",
            "model": "semantic",
            "available": True,
            "cached": True,
            "release_sha": "oldsha",
        },
        expected_sha="newsha",
        require_semantic=True,
    )
    assert any("release_sha" in err for err in errors_sha)

    # Uncached semantic weights must fail
    errors_cache = gate.validate_deploy_gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={
            "status": "ok",
            "model": "semantic",
            "available": True,
            "cached": False,
            "release_sha": "abc",
        },
        expected_sha="abc",
        require_semantic=True,
    )
    assert any("cached is False" in err for err in errors_cache)

    # Valid semantic production payload passes (requires full cache + loaded + inference canary evidence)
    assert (
        gate.validate_deploy_gate(
            health_payload={"status": "ok"},
            ready_payload={"status": "ok"},
            ml_payload={
                "status": "ok",
                "model": "semantic",
                "available": True,
                "cached": True,
                "loaded": True,
                "embedding_cached": True,
                "nli_cached": True,
                "inference_verified": True,
                "release_sha": "abc",
            },
            expected_sha="abc",
            require_semantic=True,
        )
        == []
    )
