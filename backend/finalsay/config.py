"""Application configuration via pydantic-settings.

All settings are driven by environment variables with the ``FINALSAY_`` prefix
(see design.md section 2). A ``.env`` file in the working directory is honored.
Defaults use SQLite, local semantic comparison, and a LOCAL anchor. The cached
semantic models run on CPU without paid APIs; a first run may need model weights.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Feature switches and runtime configuration."""

    model_config = SettingsConfigDict(
        env_prefix="FINALSAY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Literal["development", "production"] = "development"
    offline: bool = False
    allow_offline_source_polling: bool = False

    @property
    def live_polling_allowed(self) -> bool:
        return not self.offline or self.allow_offline_source_polling

    debug: bool = False
    seed_demo_users: bool = False
    trust_proxy_headers: bool = False
    trusted_proxy_hops: int = Field(default=1, ge=1, le=10)

    # Database (SQLite default; Postgres opt-in via FINALSAY_DATABASE_URL).
    database_url: str = "sqlite:///./finalsay.db"

    # Comparison model: mock (fast, zero-RAM rule-engine) | semantic (ML-based).
    # Mock is the resilient default for constrained container environments (e.g. 512MB-1GB RAM).
    comparison_model: str = "mock"
    hf_model_name: str = "facebook/bart-large-mnli"
    semantic_embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    semantic_nli_model: str = "cross-encoder/nli-deberta-v3-small"

    # Anchor: local append-only hash chain (default) | polygon (opt-in).
    anchor: str = "local"

    # Gates are validated on non-held-out fixtures; scores are not calibrated probabilities.
    confidence_threshold: float = 0.20
    semantic_candidate_threshold: float = 0.55

    # Auth (HS256 signing secret; dev default, override in production).
    jwt_secret: str = "dev-insecure-finalsay-secret-change-me"
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 60 * 24
    initial_admin_email: str | None = None
    initial_admin_password: str | None = None

    # Comma-separated browser origins allowed to call the API ("*" allows all).
    cors_origins: str = "*"

    # Automatic public notice polling; set to 0 to disable the background poller.
    # Poll public notice portals on interval (0 disables background polling to prevent
    # SQLite lock contention on single-worker deployments; admin can still trigger manual scrape).
    scrape_interval_seconds: int = Field(default=0, ge=0)
    enable_background_scheduler: bool = True
    cron_secret: str | None = Field(default=None, repr=False)
    scrape_connect_timeout_seconds: int = Field(default=18, ge=5, le=60)
    scrape_proxy_url: str | None = Field(default=None, repr=False)
    scrape_proxy_hosts: str = ""
    remote_sync_only_slugs: str = ""
    remote_poller_url: str = ""
    remote_poller_slugs: str = ""

    # Optional Google service-account file for official Delhi catalog PDFs
    # stored in Drive. The account needs read access to the linked files.
    google_drive_service_account_file: str | None = None

    # Polygon Amoy on-chain anchoring (only used when anchor == "polygon").
    polygon_rpc_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "POLYGON_AMOY_RPC_URL", "FINALSAY_POLYGON_RPC_URL"
        ),
    )
    polygon_private_key: str | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "POLYGON_AMOY_PRIVATE_KEY", "FINALSAY_POLYGON_PRIVATE_KEY"
        ),
    )
    polygon_contract: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "FINALSAY_ANCHOR_CONTRACT_ADDRESS", "FINALSAY_POLYGON_CONTRACT"
        ),
    )
    polygon_chain_id: int = Field(
        default=80002,
        validation_alias=AliasChoices(
            "POLYGON_AMOY_CHAIN_ID", "FINALSAY_POLYGON_CHAIN_ID"
        ),
    )
    polygon_receipt_timeout: int = 45

    # Optional Azure Blob Storage for persisting redacted submission artifacts.
    azure_blob_connection_string: str | None = Field(default=None, repr=False)
    azure_blob_container: str = "finalsay-uploads"

    # Optional Postgres SSL enforcement (auto-enabled for *.postgres.database.azure.com).
    database_ssl_require: bool = False

    # Sliding-window auth rate limiting (protects login, register, password reset).
    rate_limit_enabled: bool = True
    auth_rate_limit_max: int = Field(default=30, ge=1)
    auth_rate_limit_window_seconds: int = Field(default=60, ge=1)
    password_reset_ttl_minutes: int = Field(default=15, ge=1, le=1440)
    public_app_url: str = "http://localhost:5173"
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str | None = None
    smtp_password: str | None = Field(default=None, repr=False)
    smtp_from: str | None = None
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False

    # OCR: path to the tesseract binary, if present ("auto" -> autodetect).
    tesseract_cmd: str = "auto"
    tesseract_languages: str = "eng"

    @model_validator(mode="after")
    def require_safe_production_configuration(self) -> "Settings":
        """Validate comparison/anchor values and refuse unsafe production defaults."""
        self.comparison_model = self.comparison_model.strip().lower()
        self.anchor = self.anchor.strip().lower()

        if self.comparison_model not in {"mock", "semantic", "hf"}:
            raise ValueError(
                f"unsupported FINALSAY_COMPARISON_MODEL={self.comparison_model!r}; expected semantic, hf, or mock"
            )
        if self.anchor not in {"local", "polygon"}:
            raise ValueError(
                f"unsupported FINALSAY_ANCHOR={self.anchor!r}; expected local or polygon"
            )

        if self.environment != "production":
            return self

        if (
            self.jwt_secret == "dev-insecure-finalsay-secret-change-me"
            or len(self.jwt_secret) < 32
        ):
            raise ValueError(
                "production requires FINALSAY_JWT_SECRET with at least 32 characters"
            )

        if not self.database_url.startswith(
            ("postgresql://", "postgresql+psycopg2://")
        ):
            raise ValueError(
                "production requires FINALSAY_DATABASE_URL using the installed PostgreSQL driver"
            )

        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        invalid_origins = []
        for origin in origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or "*" in parsed.netloc
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                invalid_origins.append(origin)
        if not origins or invalid_origins:
            raise ValueError(
                "production requires explicit HTTPS origins in FINALSAY_CORS_ORIGINS"
            )

        if "public_app_url" not in self.model_fields_set and self.public_app_url == "http://localhost:5173":
            self.public_app_url = origins[0]
        app_parsed = urlsplit(self.public_app_url.strip())
        if (
            app_parsed.scheme != "https"
            or not app_parsed.hostname
            or app_parsed.hostname.lower() in {"localhost", "127.0.0.1", "0.0.0.0"}
            or "*" in app_parsed.netloc
        ):
            raise ValueError(
                "production requires explicit non-local HTTPS FINALSAY_PUBLIC_APP_URL"
            )
        self.public_app_url = self.public_app_url.strip().rstrip("/")

        if self.comparison_model == "mock":
            raise ValueError("production cannot use the mock comparison model")

        if self.anchor == "polygon" and not (
            self.polygon_rpc_url and self.polygon_private_key and self.polygon_contract
        ):
            raise ValueError(
                "production with FINALSAY_ANCHOR=polygon requires POLYGON_AMOY_RPC_URL, POLYGON_AMOY_PRIVATE_KEY, and FINALSAY_ANCHOR_CONTRACT_ADDRESS"
            )

        if self.scrape_interval_seconds == 0:
            raise ValueError("production requires scheduled official-source polling")

        return self


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
