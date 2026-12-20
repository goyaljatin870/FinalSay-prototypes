"""Small forward-only migrations for the prototype's SQLite/Postgres schema.

The project originally created its schema with ``metadata.create_all`` and had
no migration runner. New tables are created from ORM metadata; this module adds
the new nullable/defaulted columns to existing databases before the app serves
requests. Statements are intentionally explicit so they remain auditable.
"""

from __future__ import annotations

from contextlib import contextmanager
import threading
from sqlalchemy import Date, Engine, bindparam, inspect, text

from finalsay.services.notice_dates import parse_publication_date

_MIGRATION_ADVISORY_LOCK_KEY = 88421001
_MIGRATION_LOCK_STATE = threading.local()


@contextmanager
def migration_lock(engine: Engine):
    """Serialize DDL/onboarding/corpus seeding across concurrent PostgreSQL replicas."""
    if engine.dialect.name != "postgresql":
        yield
        return
    depth = getattr(_MIGRATION_LOCK_STATE, "depth", 0)
    if depth > 0:
        _MIGRATION_LOCK_STATE.depth = depth + 1
        try:
            yield
        finally:
            _MIGRATION_LOCK_STATE.depth = depth
        return
    with engine.connect() as lock_conn:
        lock_conn.exec_driver_sql(f"SELECT pg_advisory_lock({_MIGRATION_ADVISORY_LOCK_KEY})")
        lock_conn.commit()
        _MIGRATION_LOCK_STATE.depth = 1
        try:
            yield
        finally:
            _MIGRATION_LOCK_STATE.depth = 0
            try:
                lock_conn.exec_driver_sql(f"SELECT pg_advisory_unlock({_MIGRATION_ADVISORY_LOCK_KEY})")
                lock_conn.commit()
            except Exception:
                pass


def initialize_database(engine: Engine) -> None:
    """Create missing ORM tables and run forward-only migrations under one advisory lock."""
    from finalsay.db import Base
    from finalsay import models  # noqa: F401

    with migration_lock(engine):
        Base.metadata.create_all(bind=engine)
        run_migrations(engine)


_COLUMNS: dict[str, dict[str, str]] = {
    "institution": {
        "scrape_type": "VARCHAR(32) NOT NULL DEFAULT 'unconfigured'",
        "scrape_enabled": "BOOLEAN NOT NULL DEFAULT FALSE",
    },
    "user": {
        "institution_id": "INTEGER REFERENCES institution(id)",
        "active": "BOOLEAN NOT NULL DEFAULT TRUE",
        "token_version": "INTEGER NOT NULL DEFAULT 1",
    },
    "notice": {
        "submission_mode": "VARCHAR(20) NOT NULL DEFAULT 'legacy'",
        "title": "VARCHAR(500)",
        "published_date": "VARCHAR(80)",
        "published_on": "DATE",
        "student_board_position": "INTEGER",
        "source_key": "VARCHAR(500)",
        "source_document_url": "VARCHAR(1000)",
        "source_etag": "VARCHAR(500)",
        "source_last_modified": "VARCHAR(200)",
        "source_content_sha256": "VARCHAR(64)",
        "extraction_quality": "VARCHAR(24) NOT NULL DEFAULT 'unknown'",
        "source_state": "VARCHAR(20) NOT NULL DEFAULT 'active'",
        "source_last_seen_at": "TIMESTAMP",
        "source_removed_at": "TIMESTAMP",
        "admin_status": "VARCHAR(20) NOT NULL DEFAULT 'active'",
        "admin_review_note": "TEXT",
        "admin_reviewed_at": "TIMESTAMP",
        "admin_reviewed_by": 'INTEGER REFERENCES "user"(id)',
        "version_no": "INTEGER NOT NULL DEFAULT 1",
        "is_current": "BOOLEAN NOT NULL DEFAULT TRUE",
        "previous_version_id": "INTEGER REFERENCES notice(id)",
    },
    "merkle_root": {
        "anchor_chain_id": "INTEGER",
        "anchor_network": "VARCHAR(40)",
        "anchor_contract_address": "VARCHAR(42)",
        "anchor_issuer_address": "VARCHAR(42)",
        "anchor_issuer_id": "VARCHAR(64)",
        "anchor_batch_id": "VARCHAR(64)",
        "anchor_block_number": "INTEGER",
        "anchor_timestamp": "TIMESTAMP",
        "anchor_submitted_at": "TIMESTAMP",
        "anchor_status": "VARCHAR(20) NOT NULL DEFAULT 'local'",
        "anchor_error": "TEXT",
    },
    "benchmark_annotation": {
        "user_id": 'INTEGER REFERENCES "user"(id)',
    },
    "benchmark_pair": {
        "submission_text": "TEXT",
        "official_text": "TEXT",
    },
    "scrape_progress": {
        "snapshot_cursor": "VARCHAR(1000)",
        "snapshot_keys_json": "TEXT NOT NULL DEFAULT '[]'",
        "snapshot_completed_at": "TIMESTAMP",
    },
    "relation_edge": {
        "evidence_json": "TEXT",
        "candidate_score": "FLOAT",
        "student_verdict": "VARCHAR(40)",
        "student_summary": "TEXT",
        "candidate_sha256": "VARCHAR(64)",
        "extraction_sha256": "VARCHAR(64)",
        "detected_differences_json": "TEXT",
        "candidate_text_snapshot": "TEXT",
    },
}


def run_migrations(engine: Engine) -> None:
    """Add missing columns once; safe to call at every application startup."""
    with migration_lock(engine):
        inspector = inspect(engine)
        existing_tables = set(inspector.get_table_names())
        with engine.begin() as connection:
            def current_columns(tbl: str) -> set[str]:
                return {column["name"] for column in inspect(connection).get_columns(tbl)}

            # PostgreSQL enforces VARCHAR widths. Preserve complete imported links
            # and deadline text when upgrading earlier databases.
            if engine.dialect.name == "postgresql":
                for table, names in (
                    ("notice", {"deadline", "source_url"}),
                    ("notice_document_extraction", {"source_url"}),
                ):
                    if table in existing_tables:
                        for column in inspect(connection).get_columns(table):
                            name = column["name"]
                            if name in names and getattr(column["type"], "length", None):
                                connection.exec_driver_sql(
                                    f'ALTER TABLE "{table}" ALTER COLUMN "{name}" TYPE TEXT'
                                )
            for table, columns in _COLUMNS.items():
                if table not in existing_tables:
                    continue
                current = {column["name"] for column in inspect(connection).get_columns(table)}
                for name, sql_type in columns.items():
                    if name not in current:
                        if engine.dialect.name == "postgresql":
                            connection.exec_driver_sql(
                                f'ALTER TABLE "{table}" ADD COLUMN IF NOT EXISTS "{name}" {sql_type}'
                            )
                        else:
                            connection.exec_driver_sql(
                                f'ALTER TABLE "{table}" ADD COLUMN "{name}" {sql_type}'
                            )
                        current.add(name)
                        if table == "notice" and name == "published_on":
                            existing_dates = connection.exec_driver_sql(
                                "SELECT id, published_date FROM notice "
                                "WHERE published_date IS NOT NULL"
                            ).all()
                            date_updates = [
                                {
                                    "notice_id": notice_id,
                                    "published_on": parsed,
                                }
                                for notice_id, raw_date in existing_dates
                                if (parsed := parse_publication_date(raw_date)) is not None
                            ]
                            if date_updates:
                                connection.execute(
                                    text(
                                        "UPDATE notice SET published_on = :published_on "
                                        "WHERE id = :notice_id"
                                    ).bindparams(bindparam("published_on", type_=Date)),
                                    date_updates,
                                )
            if "notice" in existing_tables:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_notice_student_feed "
                    "ON notice (institution_id, kind, is_current, published_on, id)"
                )
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_notice_official_lookup "
                    "ON notice (kind, is_current, admin_status, source_state, institution_id)"
                )
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_notice_source_key ON notice (source_key)"
                )
                if "submitted_by" in current_columns("notice"):
                    connection.exec_driver_sql(
                        "CREATE INDEX IF NOT EXISTS ix_notice_submitted_by ON notice (submitted_by)"
                    )
                if "previous_version_id" in current_columns("notice"):
                    connection.exec_driver_sql(
                        "CREATE INDEX IF NOT EXISTS ix_notice_previous_version_id ON notice (previous_version_id)"
                    )
                duplicate = connection.exec_driver_sql(
                    """
                    SELECT institution_id, source_key, COUNT(*)
                    FROM notice
                    WHERE kind = 'official'
                      AND is_current = TRUE
                      AND source_key IS NOT NULL
                    GROUP BY institution_id, source_key
                    HAVING COUNT(*) > 1
                    LIMIT 1
                    """
                ).first()
                if duplicate is not None:
                    raise RuntimeError(
                        "cannot enforce unique current official source keys: "
                        f"institution_id={duplicate[0]}, source_key={str(duplicate[1])[:120]!r}, "
                        f"count={duplicate[2]}; resolve duplicate current rows before startup"
                    )
                connection.exec_driver_sql(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_notice_current_official_source_key
                    ON notice (institution_id, source_key)
                    WHERE kind = 'official' AND is_current = TRUE AND source_key IS NOT NULL
                    """
                )
            if "scrape_run" in existing_tables:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_scrape_run_inst_completed "
                    "ON scrape_run (institution_id, status, completed_at, id)"
                )
            if "scrape_schedule_state" in existing_tables and "last_success_at" not in current_columns("scrape_schedule_state"):
                connection.exec_driver_sql(
                    "ALTER TABLE scrape_schedule_state ADD COLUMN last_success_at TIMESTAMP"
                )
            if "user" in existing_tables:
                connection.exec_driver_sql(
                    'CREATE INDEX IF NOT EXISTS ix_user_role_active ON "user" (role, active)'
                )
                connection.exec_driver_sql(
                    'CREATE INDEX IF NOT EXISTS ix_user_email_lower ON "user" (lower(email))'
                )
            if "notice_field" in existing_tables:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_notice_field_notice_id ON notice_field (notice_id)"
                )
            if "relation_edge" in existing_tables:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_relation_edge_src_notice ON relation_edge (src_notice_id)"
                )
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_relation_edge_dst_notice ON relation_edge (dst_notice_id)"
                )
            if "review_case" in existing_tables:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_review_case_edge_id ON review_case (edge_id)"
                )
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_review_case_status ON review_case (status)"
                )
            if "merkle_root" in existing_tables:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_merkle_root_day_hash ON merkle_root (day, root_hash)"
                )
            if "merkle_proof" in existing_tables:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_merkle_proof_root_id ON merkle_proof (root_id)"
                )
            if "anchor_block" in existing_tables:
                dup_block = connection.exec_driver_sql(
                    'SELECT "index", COUNT(*) FROM anchor_block GROUP BY "index" HAVING COUNT(*) > 1 LIMIT 1'
                ).first()
                if dup_block is not None:
                    raise RuntimeError(
                        f"Duplicate anchor block index {dup_block[0]} ({dup_block[1]} rows). "
                        "Reconcile the historical records before upgrading."
                    )
                connection.exec_driver_sql(
                    'CREATE UNIQUE INDEX IF NOT EXISTS uq_anchor_block_index ON anchor_block ("index")'
                )
            if "benchmark_annotation" in existing_tables:
                duplicate_annotation = connection.exec_driver_sql(
                    """
                    SELECT user_id, pair_id, COUNT(*)
                    FROM benchmark_annotation
                    WHERE user_id IS NOT NULL
                    GROUP BY user_id, pair_id
                    HAVING COUNT(*) > 1
                    LIMIT 1
                    """
                ).first()
                if duplicate_annotation is not None:
                    raise RuntimeError(
                        "cannot enforce one benchmark annotation per reviewer and pair: "
                        f"user_id={duplicate_annotation[0]}, pair_id={duplicate_annotation[1]}, "
                        f"count={duplicate_annotation[2]}; resolve duplicate annotations before startup"
                    )
                connection.exec_driver_sql(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS
                        uq_benchmark_annotation_reviewer_pair
                    ON benchmark_annotation (user_id, pair_id)
                    WHERE user_id IS NOT NULL
                    """
                )
            if "institution" in existing_tables:
                connection.exec_driver_sql(
                    """
                    UPDATE institution
                    SET source_url = 'https://www.thapar.edu/students/pages/student-notices'
                    WHERE slug = 'thapar-institute' AND scrape_type = 'thapar_html'
                      AND source_url = 'https://www.thapar.edu/students/pages/dean-academics-notice-board'
                    """
                )
                connection.exec_driver_sql(
                    """
                    UPDATE institution
                    SET source_url = 'https://www.nitj.ac.in/api/notice/get/all'
                    WHERE scrape_type = 'nitj_api'
                      AND source_url = 'https://www.nitj.ac.in/api/academicnotices/get/all'
                    """
                )
