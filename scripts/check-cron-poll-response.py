#!/usr/bin/env python3
"""Validate /api/ingest/cron?wait=true and schedule freshness payloads."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import sys


ALLOWED_STATUSES = {"ok", "not_due", "busy", "partial"}
_MAX_FUTURE_SKEW_SECONDS = 120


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
    allow_degraded_slugs: set[str] | None = None,
) -> list[str]:
    """Return validation failure messages; empty list means valid."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["Cron response is not a JSON object."]

    status = payload.get("status")
    if status == "error":
        errors.append(f"Cron poll failed with status='error': {payload}")
        return errors
    if status == "paused":
        errors.append("Scheduled source polling is disabled or paused (status='paused').")
        return errors
    if status not in ALLOWED_STATUSES:
        errors.append(f"Unexpected cron poll status {status!r}; expected one of {sorted(ALLOWED_STATUSES)}.")
        return errors

    checked = payload.get("checked_sources")
    count = payload.get("errors", 0)
    failed = payload.get("failed_sources", [])
    if not isinstance(failed, list) or not all(isinstance(x, str) and x for x in failed):
        return ["Invalid failed_sources"]
    if type(count) is not int or count < 0:
        return ["Invalid error count"]
    if status in {"ok", "partial"} and (type(checked) is not int or checked <= 0):
        return ["No checked sources"]
    if status == "ok" and (failed or count):
        return ["Successful cycle reported failures"]
    if set(failed) - (allow_degraded_slugs or set()):
        return ["Required sources failed: " + ", ".join(failed)]
    if status == "partial" and (not failed or checked <= count or count > len(failed)):
        return ["Partial cycle lacks successful coverage or has unexplained errors"]
    if status == "not_due" and payload.get("has_successful_coverage") is False:
        return ["No successful source coverage"]
    if status in {"busy", "not_due"} and count:
        return ["Unexpected errors on skipped cycle"]
    ts_label = "last_completed_at" if failed else "last_success_at"
    raw_ts = payload.get(ts_label)

    require_fresh = bool(max_age_seconds is not None and max_age_seconds > 0)
    if status in {"ok", "partial"} or require_fresh:
        ts = _parse_iso_utc(raw_ts)
        if ts is None:
            errors.append(f"Cron status {status!r} lacks a valid {ts_label} freshness timestamp.")
            return errors
        ref = now_utc or datetime.now(timezone.utc)
        if ts - ref > timedelta(seconds=_MAX_FUTURE_SKEW_SECONDS):
            errors.append(f"Cron {ts_label} timestamp is unexpectedly in the future ({raw_ts!r}).")
        if require_fresh:
            age = (ref - ts).total_seconds()
            if age > max_age_seconds:
                errors.append(
                    f"Latest scheduled poll success is stale ({int(age)}s old > {max_age_seconds}s)."
                )
    elif raw_ts is not None:
        ts = _parse_iso_utc(raw_ts)
        ref = now_utc or datetime.now(timezone.utc)
        if ts is None:
            errors.append(f"Cron {ts_label} is present but malformed.")
        elif ts - ref > timedelta(seconds=_MAX_FUTURE_SKEW_SECONDS):
            errors.append(f"Cron {ts_label} timestamp is unexpectedly in the future ({raw_ts!r}).")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-age-seconds", type=int, default=None)
    parser.add_argument(
        "--allow-degraded-slugs",
        default="",
        help="Comma-separated source slugs allowed to remain degraded (e.g. Azure AS8075 blocked portals).",
    )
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

    allowed = {s.strip() for s in str(args.allow_degraded_slugs).split(",") if s.strip()}
    errors = validate_cron_payload(
        payload,
        max_age_seconds=args.max_age_seconds,
        allow_degraded_slugs=allowed,
    )
    if errors:
        for err in errors:
            print(f"CRON CHECK FAILED: {err}", file=sys.stderr)
        return 1
    failed = payload.get("failed_sources") or []
    if failed:
        print(f"CRON CHECK PASSED (degraded={','.join(str(s) for s in failed)}): status={payload.get('status')}")
    else:
        print(f"CRON CHECK PASSED: status={payload.get('status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
