"""From backend run python -m pytest -v <path to this file>.
Tests local validation functions only. No network requests or real polls.
"""
from pathlib import Path
import runpy
import pytest

SCRIPTS = Path.cwd().parent / "scripts"
cron = runpy.run_path(str(SCRIPTS / "check-cron-poll-response.py"))["validate_cron_payload"]
gate = runpy.run_path(str(SCRIPTS / "verify-deploy-gate.py"))["validate_deploy_gate"]


@pytest.mark.parametrize("payload", [
    {"status": "busy"},
    {"status": "not_due"},
    {"status": "partial", "errors": 5},
    {"status": "ok"},
    {"status": "ok", "last_success_at": "2020-01-01T00:00:00Z"},
    {"status": "error"},
])
def test_cannot_prove_freshness(payload):
    assert cron(payload, max_age_seconds=3600), "No evidence of a fresh successful cycle"


def test_require_semantic_rejects_missing_model_evidence():
    errors = gate(
        health_payload={"status": "ok"},
        ready_payload={"status": "ok"},
        ml_payload={"status": "ok", "model": "semantic", "available": True, "release_sha": "abc"},
        expected_sha="abc",
        require_semantic=True,
    )
    assert errors, "A mode label alone does not establish inference readiness"
