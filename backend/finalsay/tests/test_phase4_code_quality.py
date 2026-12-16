"""Phase 4 code quality, upload filename, dead-branch, and migration idempotency tests."""

from __future__ import annotations

from fastapi import HTTPException
import pytest

from finalsay.api.ingestion import _validate_upload_filename
from finalsay.db import engine
from finalsay.migrations import initialize_database


def test_validate_upload_filename_allows_dotted_person_names_and_blocks_executables():
    assert _validate_upload_filename("Dr.Sh.Sharma notice.pdf", "application/pdf") == "Dr.Sh.Sharma notice.pdf"
    assert _validate_upload_filename("v1.2_circular.png", "image/png") == "v1.2_circular.png"

    for bad in ("shell.sh", "payload.pdf.exe", "dropper.exe.pdf", "../secret.pdf"):
        with pytest.raises(HTTPException):
            _validate_upload_filename(bad, "application/pdf")


def test_initialize_database_is_idempotent():
    initialize_database(engine)
    initialize_database(engine)
