"""Post-deployment gate for FinalSay backend revisions.

Verifies health, database readiness, semantic ML readiness, and optional release SHA
without invoking expensive model inference on public HTTP endpoints.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def _fetch_json(url: str, timeout: float = 15.0) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError(f"Expected JSON object from {url}")
            return resp.status, data
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} from {url}") from exc
    except (urllib.error.URLError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"Invalid response from {url}: {exc}") from exc


def validate_deploy_gate(
    *,
    health_payload: dict,
    ready_payload: dict,
    ml_payload: dict,
    expected_sha: str | None = None,
    require_semantic: bool = True,
) -> list[str]:
    """Return a list of failure reasons; empty list means deploy gate passed."""
    errors: list[str] = []
    if health_payload.get("status") != "ok":
        errors.append(f"/health status is {health_payload.get('status')!r}, expected 'ok'")
    if ready_payload.get("status") != "ok":
        errors.append(f"/health/ready status is {ready_payload.get('status')!r}, expected 'ok'")

    ml_status = ml_payload.get("status")
    ml_model = ml_payload.get("model")
    if ml_status != "ok":
        errors.append(f"/health/ml status is {ml_status!r}, expected 'ok'")
    if not ml_payload.get("available"):
        errors.append(f"/health/ml available is {ml_payload.get('available')!r}, expected True")
    if require_semantic and ml_model != "semantic":
        errors.append(f"/health/ml model is {ml_model!r}, expected 'semantic'")
    if require_semantic and ml_payload.get("cached") is False:
        errors.append("/health/ml cached is False in semantic mode")
    if expected_sha:
        actual_sha = ml_payload.get("release_sha")
        if actual_sha != expected_sha:
            errors.append(f"/health/ml release_sha is {actual_sha!r}, expected {expected_sha!r}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True, help="Backend /api base URL")
    parser.add_argument("--expected-sha", default=None, help="Expected release SHA")
    parser.add_argument(
        "--require-semantic",
        action="store_true",
        help="Fail if model != 'semantic' or weights are uncached",
    )
    args = parser.parse_args(argv)
    base = args.api_url.rstrip("/")

    try:
        _, health = _fetch_json(f"{base}/health")
        _, ready = _fetch_json(f"{base}/health/ready")
        _, ml = _fetch_json(f"{base}/health/ml")
    except RuntimeError as exc:
        print(f"DEPLOY GATE FAILED: {exc}", file=sys.stderr)
        return 1

    errors = validate_deploy_gate(
        health_payload=health,
        ready_payload=ready,
        ml_payload=ml,
        expected_sha=args.expected_sha,
        require_semantic=args.require_semantic,
    )
    if errors:
        for err in errors:
            print(f"DEPLOY GATE FAILED: {err}", file=sys.stderr)
        return 1

    print(
        f"DEPLOY GATE PASSED: model={ml.get('model')} status={ml.get('status')} "
        f"release_sha={ml.get('release_sha')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
