"""Optional Azure Blob Storage persistence for submission uploads."""

from __future__ import annotations

import logging
from typing import Protocol

from finalsay.config import get_settings

logger = logging.getLogger(__name__)


class _ContainerClient(Protocol):
    def upload_blob(self, name: str, data: bytes, overwrite: bool = True, **kwargs) -> object: ...


def _get_container_client(connection_string: str, container_name: str) -> _ContainerClient:
    from azure.storage.blob import BlobServiceClient  # type: ignore[import-untyped]

    service = BlobServiceClient.from_connection_string(connection_string)
    container = service.get_container_client(container_name)
    try:
        if not container.exists():
            container.create_container()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Azure Blob container check skipped (%s)", type(exc).__name__)
    return container


def upload_submission_artifact(
    *,
    submission_id: int,
    sha256_hex: str,
    content_type: str,
    payload: bytes,
) -> str | None:
    """Persist an upload artifact to Azure Blob Storage when configured.

    Returns the blob path on success, or ``None`` when Azure Blob Storage is not
    configured or upload is unavailable so local/SQLite runs stay self-contained.
    """
    settings = get_settings()
    conn_str = (settings.azure_blob_connection_string or "").strip()
    if settings.offline or not conn_str:
        return None

    normalized_ct = content_type.split(";", 1)[0].strip().lower()
    ext = {
        "text/plain": "txt",
        "application/json": "json",
        "application/pdf": "pdf",
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/jpg": "jpg",
        "image/gif": "gif",
        "image/webp": "webp",
    }.get(normalized_ct, "bin")
    blob_name = f"submissions/{submission_id}/{sha256_hex}.{ext}"

    try:
        from azure.storage.blob import ContentSettings  # type: ignore[import-untyped]

        client = _get_container_client(conn_str, settings.azure_blob_container)
        client.upload_blob(
            name=blob_name,
            data=payload,
            overwrite=True,
            content_settings=ContentSettings(content_type=content_type),
        )
        return blob_name
    except ImportError:
        logger.warning("azure-storage-blob package not installed; skipping blob upload")
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Azure Blob upload failed for submission %s (%s)",
            submission_id,
            type(exc).__name__,
        )
        return None
