"""Minimal stdlib WSGI entrypoint for the Azure India region poller Web App.

Deployed to an Azure App Service (Linux Python 3.11, F1 Free tier) in
``centralindia`` / ``southindia`` so DU and Mumbai University portals are
polled from an Indian Azure egress IP and synced to ``POST /api/ingest/sync``.
"""

from __future__ import annotations

import hmac
import json
import os
from typing import Callable, Iterable
from urllib.parse import parse_qs

from finalsay.services.remote_sync import run_remote_sync

DEFAULT_SLUGS = ("university-of-delhi", "university-of-mumbai")


def _json_response(
    start_response: Callable[..., object],
    status: str,
    payload: dict[str, object],
) -> list[bytes]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    start_response(
        status,
        [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
        ],
    )
    return [body]


def _parse_slugs(query_string: str) -> list[str]:
    params = parse_qs(query_string or "", keep_blank_values=False)
    raw_items = params.get("slugs") or []
    if not raw_items:
        env_raw = os.environ.get("FINALSAY_DEFAULT_SLUGS", "")
        if env_raw.strip():
            raw_items = [env_raw]
    slugs: list[str] = []
    for item in raw_items:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in slugs:
                slugs.append(cleaned)
    return slugs or list(DEFAULT_SLUGS)


def application(
    environ: dict[str, object],
    start_response: Callable[..., object],
) -> Iterable[bytes]:
    """WSGI application handling ``GET /health`` and ``POST /sync``."""
    method = str(environ.get("REQUEST_METHOD") or "GET").upper()
    path = str(environ.get("PATH_INFO") or "/")

    if method == "GET" and path in {"/", "/health"}:
        return _json_response(
            start_response,
            "200 OK",
            {"status": "ok", "service": "finalsay-india-poller"},
        )

    if path != "/sync":
        return _json_response(start_response, "404 Not Found", {"detail": "Not found"})

    if method != "POST":
        return _json_response(start_response, "405 Method Not Allowed", {"detail": "Method not allowed"})

    expected_secret = os.environ.get("FINALSAY_CRON_SECRET", "").strip()
    api_url = os.environ.get("FINALSAY_BACKEND_API_URL", "").strip()
    if not expected_secret or not api_url:
        return _json_response(
            start_response,
            "503 Service Unavailable",
            {"detail": "India poller backend URL or cron secret is not configured."},
        )

    provided_secret = str(environ.get("HTTP_X_CRON_SECRET") or "").strip()
    if not provided_secret or not hmac.compare_digest(
        provided_secret.encode("utf-8"),
        expected_secret.encode("utf-8"),
    ):
        return _json_response(start_response, "401 Unauthorized", {"detail": "Invalid cron secret."})

    slugs = _parse_slugs(str(environ.get("QUERY_STRING") or ""))
    try:
        summary = run_remote_sync(api_url=api_url, slugs=slugs, cron_secret=expected_secret)
    except Exception as exc:  # noqa: BLE001
        return _json_response(
            start_response,
            "502 Bad Gateway",
            {"status": "error", "detail": f"{type(exc).__name__}: {str(exc)[:300]}"},
        )

    status_code = "200 OK" if not summary.get("had_errors") else "502 Bad Gateway"
    payload = dict(summary)
    payload.setdefault("status", "error" if summary.get("had_errors") else "ok")
    return _json_response(start_response, status_code, payload)
