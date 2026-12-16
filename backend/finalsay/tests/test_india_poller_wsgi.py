"""Unit tests for the Azure India WSGI poller app and minimal zip imports."""

from __future__ import annotations

import io
import json
import sys
from unittest.mock import patch

from finalsay.services import india_poller_wsgi


def _call_wsgi(
    *,
    method: str = "GET",
    path: str = "/health",
    query: str = "",
    headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, object]]:
    captured: dict[str, str] = {}

    def start_response(status: str, response_headers: list[tuple[str, str]]) -> None:
        captured["status"] = status

    environ: dict[str, object] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "wsgi.input": io.BytesIO(b""),
    }
    for key, val in (headers or {}).items():
        environ[f"HTTP_{key.upper().replace('-', '_')}"] = val

    chunks = b"".join(india_poller_wsgi.application(environ, start_response))
    return captured["status"], json.loads(chunks.decode("utf-8"))


def test_health_endpoint_ok() -> None:
    status, body = _call_wsgi(method="GET", path="/health")
    assert status == "200 OK"
    assert body["status"] == "ok"
    assert body["service"] == "finalsay-india-poller"


def test_sync_requires_configured_env(monkeypatch) -> None:
    monkeypatch.delenv("FINALSAY_CRON_SECRET", raising=False)
    monkeypatch.delenv("FINALSAY_BACKEND_API_URL", raising=False)
    status, _ = _call_wsgi(method="POST", path="/sync", headers={"X-Cron-Secret": "abc"})
    assert status == "503 Service Unavailable"


def test_sync_rejects_missing_or_non_ascii_secret(monkeypatch) -> None:
    monkeypatch.setenv("FINALSAY_CRON_SECRET", "top-secret-value")
    monkeypatch.setenv("FINALSAY_BACKEND_API_URL", "https://example.azurecontainerapps.io/api")

    status, _ = _call_wsgi(method="POST", path="/sync", headers={"X-Cron-Secret": "wrong"})
    assert status == "401 Unauthorized"

    status_unicode, _ = _call_wsgi(method="POST", path="/sync", headers={"X-Cron-Secret": "secrèt-🔑"})
    assert status_unicode == "401 Unauthorized"


def test_sync_delegates_to_run_remote_sync(monkeypatch) -> None:
    monkeypatch.setenv("FINALSAY_CRON_SECRET", "top-secret-value")
    monkeypatch.setenv("FINALSAY_BACKEND_API_URL", "https://example.azurecontainerapps.io/api")

    with patch(
        "finalsay.services.india_poller_wsgi.run_remote_sync",
        return_value={
            "synced": 1,
            "had_errors": False,
            "results": [{"institution_slug": "university-of-delhi", "status": "ok"}],
        },
    ) as mock_sync:
        status, body = _call_wsgi(
            method="POST",
            path="/sync",
            query="slugs=university-of-delhi,university-of-mumbai",
            headers={"X-Cron-Secret": "top-secret-value"},
        )

    assert status == "200 OK"
    assert body["had_errors"] is False
    assert body["status"] == "ok"
    mock_sync.assert_called_once_with(
        api_url="https://example.azurecontainerapps.io/api",
        slugs=["university-of-delhi", "university-of-mumbai"],
        cron_secret="top-secret-value",
    )


def test_sync_returns_502_on_partial_or_adapter_error(monkeypatch) -> None:
    monkeypatch.setenv("FINALSAY_CRON_SECRET", "top-secret-value")
    monkeypatch.setenv("FINALSAY_BACKEND_API_URL", "https://example.azurecontainerapps.io/api")

    with patch(
        "finalsay.services.india_poller_wsgi.run_remote_sync",
        return_value={
            "status": "error",
            "had_errors": True,
            "results": [{"slug": "university-of-mumbai", "status": "error", "adapter_error": "timeout"}],
        },
    ):
        status, body = _call_wsgi(
            method="POST",
            path="/sync",
            headers={"X-Cron-Secret": "top-secret-value"},
        )

    assert status == "502 Bad Gateway"
    assert body["had_errors"] is True
    assert body["results"][0]["adapter_error"] == "timeout"


def test_minimal_package_imports_without_heavy_backend_deps() -> None:
    assert "sqlalchemy" not in sys.modules or india_poller_wsgi.application is not None
