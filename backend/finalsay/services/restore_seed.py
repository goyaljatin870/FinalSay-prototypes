"""Restore pre-scraped notice seed database on startup if database is empty."""

from __future__ import annotations

import gzip
import logging
import os
import shutil
import sqlite3

logger = logging.getLogger(__name__)


def _sqlite_target_path() -> str | None:
    db_url = os.environ.get("FINALSAY_DATABASE_URL", "").strip()
    if db_url:
        if not db_url.startswith("sqlite:"):
            return None
        path = db_url.removeprefix("sqlite:///")
        if path == ":memory:" or not path:
            return None
        return path
    return "/app/finalsay.db" if os.path.exists("/app") else "finalsay.db"


def restore_if_needed() -> None:
    target_path = _sqlite_target_path()
    if not target_path:
        return
    seed_candidates = [
        "/app/finalsay_seed.db.gz",
        os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "finalsay_seed.db.gz")
        ),
        "finalsay_seed.db.gz",
    ]
    seed_path = next((p for p in seed_candidates if os.path.exists(p)), None)
    if not seed_path:
        return

    should_restore = False
    if not os.path.exists(target_path) or os.path.getsize(target_path) < 100_000:
        should_restore = True
    else:
        try:
            conn = sqlite3.connect(target_path)
            cur = conn.cursor()
            cur.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='notice'"
            )
            has_table = cur.fetchone()[0]
            if not has_table:
                should_restore = True
            else:
                cur.execute("SELECT count(*) FROM notice")
                count = cur.fetchone()[0]
                if count < 3000:
                    should_restore = True
            conn.close()
        except Exception:
            should_restore = True

    if should_restore:
        print(f"==> Restoring full notice seed corpus from {seed_path} to {target_path}...")
        tmp_path = f"{target_path}.tmp"
        try:
            parent_dir = os.path.dirname(os.path.abspath(target_path))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            with gzip.open(seed_path, "rb") as f_in, open(tmp_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            os.replace(tmp_path, target_path)
            for sidecar in (f"{target_path}-wal", f"{target_path}-shm"):
                if os.path.exists(sidecar):
                    os.remove(sidecar)
            print(f"==> Restored {target_path} successfully ({os.path.getsize(target_path)} bytes).")
        except Exception as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            print(f"==> Warning: Could not restore seed database: {exc}")

    # Ensure Thapar source records are consolidated and active
    try:
        if os.path.exists(target_path):
            conn = sqlite3.connect(target_path)
            cur = conn.cursor()
            cur.execute("UPDATE user SET institution_id = 4 WHERE institution_id = 10")
            cur.execute("UPDATE notice SET institution_id = 4 WHERE institution_id = 10")
            cur.execute("UPDATE scrape_run SET institution_id = 4 WHERE institution_id = 10")
            cur.execute("UPDATE institution SET active = 0, scrape_enabled = 0 WHERE id = 10")
            cur.execute("UPDATE institution SET active = 1, scrape_enabled = 1 WHERE id = 4")
            if should_restore:
                cur.execute(
                    "UPDATE scrape_schedule_state SET status = 'idle', failure_streak = 0, last_error = NULL "
                    "WHERE id = 1"
                )
            conn.commit()
            conn.close()
    except Exception:
        pass


if __name__ == "__main__":
    restore_if_needed()
