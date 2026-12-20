"""Remote institutional scraper sync helper for region-reachable Azure/India runners.

Fetches active institution metadata and cache validators from
``GET /api/ingest/sync/targets``, runs the official read-only institution
adapters locally, and submits the resulting notices and run telemetry to
``POST /api/ingest/sync``.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
import sys
import urllib.error
import urllib.request

from finalsay.adapters.live import create_live_adapter


@dataclass
class _TargetSpec:
    slug: str
    name: str
    source_url: str
    scrape_type: str


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    cron_secret: str | None = None,
    bearer_token: str | None = None,
    timeout: float = 60.0,
) -> object:
    headers = {"Accept": "application/json"}
    if cron_secret:
        headers["X-Cron-Secret"] = cron_secret
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code} calling {url}: {body}") from exc


def run_remote_sync(
    *,
    api_url: str,
    slugs: list[str] | None = None,
    cron_secret: str | None = None,
    bearer_token: str | None = None,
) -> dict[str, object]:
    """Poll the selected live institutions and sync them to the deployed backend."""
    base = api_url.rstrip("/")
    query = f"?slugs={','.join(slugs)}" if slugs else ""
    targets = _http_json(
        f"{base}/ingest/sync/targets{query}",
        method="GET",
        cron_secret=cron_secret,
        bearer_token=bearer_token,
        timeout=30.0,
    )
    if not isinstance(targets, list):
        raise RuntimeError("Unexpected response from /ingest/sync/targets")

    results: list[dict[str, object]] = []
    requested = set(slugs or [])
    seen: set[str] = set()
    any_error = not targets
    for item in targets:
        slug = item.get("slug") if isinstance(item, dict) else None
        if not isinstance(slug, str) or not slug or slug in seen or (requested and slug not in requested):
            any_error = True
            continue
        seen.add(slug)
        spec = _TargetSpec(
            slug=str(item["slug"]),
            name=str(item["name"]),
            source_url=str(item.get("source_url") or ""),
            scrape_type=str(item.get("scrape_type") or ""),
        )
        error: str | None = None
        notices_payload: list[dict[str, object]] = []
        found = 0
        not_modified_count = 0
        snapshot_complete = False
        snapshot_keys: list[str] = []
        snapshot_cursor = None
        backfill_cursor = item.get("backfill_cursor")
        backfill_complete = bool(item.get("backfill_complete", False))
        supports_backfill = False

        try:
            adapter = create_live_adapter(spec)
            adapter.document_validators = dict(item.get("document_validators") or {})
            supports_backfill = bool(getattr(adapter, "supports_backfill", False))
            if supports_backfill:
                adapter.backfill_cursor = backfill_cursor
                adapter.backfill_complete = backfill_complete
                adapter.snapshot_cursor = item.get("snapshot_cursor")
            notices = adapter.fetch()
            found = int(getattr(adapter, "source_listing_count", len(notices)))
            not_modified_count = int(getattr(adapter, "not_modified_count", 0))
            snapshot_complete = bool(getattr(adapter, "source_snapshot_complete", False))
            snapshot_keys = sorted(getattr(adapter, "source_snapshot_keys", set()) or set())
            snapshot_cursor = getattr(adapter, "source_snapshot_cursor", None)
            if supports_backfill:
                backfill_cursor = getattr(adapter, "backfill_next_cursor", None)
                backfill_complete = bool(getattr(adapter, "backfill_complete", False))
            adapter_errors = list(getattr(adapter, "errors", []) or [])
            if adapter_errors:
                error = " | ".join(str(err)[:250] for err in adapter_errors[:8])
            for raw in notices:
                notices_payload.append({
                    "text": raw.text,
                    "source_url": raw.source_url,
                    "external_id": raw.external_id,
                    "metadata": dict(raw.metadata or {}),
                })
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {str(exc)[:500]}"

        run_status = ("partial" if found else "error") if error else "ok"
        if run_status != "ok":
            any_error = True

        batch_resp = _http_json(
            f"{base}/ingest/sync",
            method="POST",
            payload={
                "institution_slug": spec.slug,
                "found": found,
                "status": run_status,
                "error": error,
                "not_modified_count": not_modified_count,
                "snapshot_complete": snapshot_complete,
                "snapshot_keys": snapshot_keys,
                "student_board_keys": getattr(adapter, "student_board_keys", []) if not error else [],
                "snapshot_cursor": snapshot_cursor,
                "backfill_cursor": backfill_cursor,
                "backfill_complete": backfill_complete,
                "supports_backfill": supports_backfill,
                "notices": notices_payload,
            },
            cron_secret=cron_secret,
            bearer_token=bearer_token,
            timeout=120.0,
        )
        item_summary: dict[str, object] = (
            dict(batch_resp) if isinstance(batch_resp, dict) else {"institution_slug": spec.slug}
        )
        if item_summary.get("status") != "ok" or item_summary.get("institution_slug") != spec.slug:
            any_error = True
        if error:
            item_summary["adapter_error"] = error
        results.append(item_summary)

    return {
        "synced": len(results),
        "had_errors": any_error or bool(requested - seen),
        "missing_sources": sorted(requested - seen),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True, help="Backend /api base URL")
    parser.add_argument("--slugs", default="", help="Comma-separated institution slugs (default: all active)")
    parser.add_argument("--fail-on-error", action="store_true", help="Exit 1 if any institution poll reports an error")
    args = parser.parse_args(argv)

    cron_secret = os.environ.get("FINALSAY_CRON_SECRET") or os.environ.get("CRON_SECRET")
    bearer_token = os.environ.get("FINALSAY_ADMIN_TOKEN")
    slug_list = [s.strip() for s in args.slugs.split(",") if s.strip()] or None
    summary = run_remote_sync(
        api_url=args.api_url,
        slugs=slug_list,
        cron_secret=cron_secret,
        bearer_token=bearer_token,
    )
    print(json.dumps(summary, ensure_ascii=False, default=str))
    if args.fail_on_error and summary.get("had_errors"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
