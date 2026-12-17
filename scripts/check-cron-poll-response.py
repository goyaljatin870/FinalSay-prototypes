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

    checked_sources = payload.get("checked_sources")
    if status == "ok" and isinstance(checked_sources, int) and checked_sources <= 0:
        errors.append("Cron poll reported status='ok' without checking any eligible institutional source.")

    err_count = payload.get("errors")
    failed_sources = payload.get("failed_sources")
    allowed_degraded = {s.strip() for s in (allow_degraded_slugs or set()) if s and s.strip()}
    only_allowed_degraded = (
        bool(allowed_degraded)
        and isinstance(failed_sources, list)
        and len(failed_sources) > 0
        and all(str(s).strip() in allowed_degraded for s in failed_sources)
    )
    if status == "partial" and not only_allowed_degraded:
        if isinstance(failed_sources, list) and failed_sources:
            errors.append(
                f"Degraded partial poll ({err_count or len(failed_sources)} error(s)); affected sources: {', '.join(str(s) for s in failed_sources)}."
            )
        elif isinstance(err_count, int) and err_count > 0:
            errors.append(f"Degraded partial poll reported {err_count} source error(s).")

    raw_ts = payload.get("last_success_at")
    ts_label = "last_success_at"
    if raw_ts is None and only_allowed_degraded and payload.get("last_completed_at"):
        raw_ts = payload.get("last_completed_at")
        ts_label = "last_completed_at"

    fresh_degraded_run = (
        only_allowed_degraded
        and raw_ts is None
        and status == "partial"
        and isinstance(checked_sources, int)
        and checked_sources > 0
    )

    require_fresh = bool(max_age_seconds is not None and max_age_seconds > 0)
    if (status == "ok" or require_fresh) and not fresh_degraded_run:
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
