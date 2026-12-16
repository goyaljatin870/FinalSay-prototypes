#!/usr/bin/env python3
"""Validate /api/ingest/cron?wait=true and optional schedule freshness payloads."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import sys


ALLOWED_STATUSES = {"ok", "not_due", "busy", "partial"}


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_cron_payload(
    payload: object,
    *,
    max_age_seconds: int | None = None,
    now_utc: datetime | None = None,
) -> list[str]:
    """Return validation failure messages; empty list means valid."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["Cron response is not a JSON object."]

    status = payload.get("status")
    if status == "error":
        errors.append(f"Cron poll failed with status='error': {payload}")
        return errors
    if status not in ALLOWED_STATUSES:
        errors.append(f"Unexpected cron poll status {status!r}; expected one of {sorted(ALLOWED_STATUSES)}.")
        return errors

    if status == "ok" and "last_success_at" in payload:
        ts = _parse_iso_utc(payload.get("last_success_at"))
        if ts is None:
            errors.append("Cron poll reported status='ok' without a valid last_success_at timestamp.")

    if max_age_seconds is not None and max_age_seconds > 0 and "last_success_at" in payload:
        ts = _parse_iso_utc(payload.get("last_success_at"))
        if ts is None:
            errors.append("Missing valid last_success_at timestamp for freshness check.")
        else:
            ref = now_utc or datetime.now(timezone.utc)
            age = (ref - ts).total_seconds()
            if age > max_age_seconds:
                errors.append(
                    f"Latest scheduled poll success is stale ({int(age)}s old > {max_age_seconds}s)."
                )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-age-seconds", type=int, default=None)
    args = parser.parse_args(argv)

    raw = sys.stdin.read().strip()
    if not raw:
        print("CRON CHECK FAILED: empty response body", file=sys.stderr)
        return 1
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"CRON CHECK FAILED: invalid JSON ({exc})", file=sys.stderr)
        return 1

    errors = validate_cron_payload(payload, max_age_seconds=args.max_age_seconds)
    if errors:
        for err in errors:
            print(f"CRON CHECK FAILED: {err}", file=sys.stderr)
        return 1
    print(f"CRON CHECK PASSED: status={payload.get('status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
