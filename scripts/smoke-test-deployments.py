#!/usr/bin/env python3
"""Smoke-test both FinalSay frontends, backend health endpoints, and CORS preflight."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


import time


def _request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 35.0,
    retries: int = 2,
) -> tuple[int, dict[str, str], bytes]:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, dict(resp.headers), resp.read(16384)
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read(4096)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(2)
                continue
    return 0, {}, f"Request failed: {last_exc}".encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--api-url",
        default="https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api",
    )
    parser.add_argument(
        "--swa-url",
        default="https://lemon-grass-09a9c0e00.4.azurestaticapps.net",
    )
    parser.add_argument(
        "--pages-url",
        default="https://goyaljatin870.github.io/FinalSay-prototypes",
    )
    args = parser.parse_args(argv)

    api = args.api_url.rstrip("/")
    failures: list[str] = []

    for ep in ("/health", "/health/ready", "/health/ml", "/auth/capabilities"):
        status, _hdrs, body = _request(f"{api}{ep}")
        print(f"GET {api}{ep} -> {status} {body.decode('utf-8', 'replace')[:160]}")
        if status != 200:
            failures.append(f"{ep} returned {status}")

    for origin in (
        args.swa_url.rstrip("/"),
        "https://goyaljatin870.github.io",
    ):
        status, hdrs, _ = _request(
            f"{api}/auth/login",
            method="OPTIONS",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,authorization",
            },
        )
        acao = hdrs.get("access-control-allow-origin") or hdrs.get("Access-Control-Allow-Origin")
        print(f"OPTIONS {api}/auth/login Origin={origin} -> {status} ACAO={acao}")
        if status not in (200, 204) or acao not in (origin, "*"):
            failures.append(f"CORS preflight failed for {origin}: status={status} ACAO={acao}")

    for frontend_base in (args.swa_url.rstrip("/"), args.pages_url.rstrip("/")):
        for path in ("/", "/login"):
            url = f"{frontend_base}{path}"
            status, _hdrs, body = _request(url)
            has_root = b'<div id="root">' in body or b"FinalSay" in body
            print(f"GET {url} -> {status} root_html={has_root}")
            if status != 200 or not has_root:
                failures.append(f"Frontend {url} failed: status={status} root_html={has_root}")

    if failures:
        print("SMOKE TEST FAILURES:", json.dumps(failures, indent=2), file=sys.stderr)
        return 1
    print("All deployment smoke checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
