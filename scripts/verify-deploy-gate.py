"""Post-deployment gate for FinalSay backend revisions.

Verifies health, database readiness, semantic ML cache/inference evidence,
and release SHA without running expensive model inference on public HTTP routes.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def _fetch_json(url: str, timeout: float = 20.0) -> tuple[int, dict]:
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
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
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
    if not isinstance(health_payload, dict) or health_payload.get("status") != "ok":
        errors.append(f"/health status is {health_payload.get('status') if isinstance(health_payload, dict) else health_payload!r}, expected 'ok'")
    if not isinstance(ready_payload, dict) or ready_payload.get("status") != "ok":
        errors.append(f"/health/ready status is {ready_payload.get('status') if isinstance(ready_payload, dict) else ready_payload!r}, expected 'ok'")
    if not isinstance(ml_payload, dict):
        return errors + ["/health/ml response is not a JSON object"]

    ml_status = ml_payload.get("status")
    ml_model = ml_payload.get("model")
    if ml_status != "ok":
        errors.append(f"/health/ml status is {ml_status!r}, expected 'ok'")
    if ml_payload.get("available") is not True:
        errors.append(f"/health/ml available is {ml_payload.get('available')!r}, expected True")
    if require_semantic:
        if ml_model != "semantic":
            errors.append(f"/health/ml model is {ml_model!r}, expected 'semantic'")
        if ml_payload.get("cached") is not True:
            errors.append(f"/health/ml cached is {ml_payload.get('cached')!r}, expected True in semantic mode")
        if ml_payload.get("loaded") is not True:
            errors.append(f"/health/ml loaded is {ml_payload.get('loaded')!r}, expected True in semantic mode")
        if ml_payload.get("embedding_cached") is not True:
            errors.append(f"/health/ml embedding_cached is {ml_payload.get('embedding_cached')!r}, expected True")
        if ml_payload.get("nli_cached") is not True:
            errors.append(f"/health/ml nli_cached is {ml_payload.get('nli_cached')!r}, expected True")
        if ml_payload.get("inference_verified") is not True:
            errors.append(f"/health/ml inference_verified is {ml_payload.get('inference_verified')!r}, expected True")
    if expected_sha:
        actual_sha = ml_payload.get("release_sha")
        if not actual_sha or actual_sha == "unknown" or actual_sha != expected_sha:
            errors.append(f"/health/ml release_sha is {actual_sha!r}, expected {expected_sha!r}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True, help="Backend /api base URL")
    parser.add_argument("--expected-sha", default=None, help="Expected release SHA")
    parser.add_argument(
        "--require-semantic",
        action="store_true",
        help="Fail unless semantic weights are cached, loaded, and startup inference succeeded",
    )
    parser.add_argument(
        "--deadline-seconds",
        type=float,
        default=60.0,
        help="Total propagation retry budget for new container revisions",
    )
    args = parser.parse_args(argv)
    base = args.api_url.rstrip("/")
    deadline = time.monotonic() + max(0.0, args.deadline_seconds)

    last_errors: list[str] = []
    while True:
        try:
            _, health = _fetch_json(f"{base}/health")
            _, ready = _fetch_json(f"{base}/health/ready")
            _, ml = _fetch_json(f"{base}/health/ml")
            errors = validate_deploy_gate(
                health_payload=health,
                ready_payload=ready,
                ml_payload=ml,
                expected_sha=args.expected_sha,
                require_semantic=args.require_semantic,
            )
            if not errors:
                print(
                    f"DEPLOY GATE PASSED: model={ml.get('model')} status={ml.get('status')} "
                    f"inference_verified={ml.get('inference_verified')} release_sha={ml.get('release_sha')}"
                )
                return 0
            last_errors = errors
        except RuntimeError as exc:
            last_errors = [str(exc)]

        # Never retry indefinitely if SHA/model failed permanently past rollout deadline.
        if time.monotonic() >= deadline:
            for err in last_errors:
                print(f"DEPLOY GATE FAILED: {err}", file=sys.stderr)
            return 1
        time.sleep(min(5.0, max(0.5, deadline - time.monotonic())))


if __name__ == "__main__":
    raise SystemExit(main())
