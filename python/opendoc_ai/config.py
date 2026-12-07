"""Runtime configuration.

All values are overridable via environment variables with the OPENDOC_ prefix,
e.g. OPENDOC_MAX_UPLOAD_BYTES, OPENDOC_DATABASE_URL, OPENDOC_DATA_DIR.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPENDOC_", env_file=".env", extra="ignore")

    # Storage
    data_dir: Path = Path("data")
    # S3-compatible is optional; when unset, LocalObjectStore is used.
    s3_endpoint: str | None = None
    s3_bucket: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: str | None = None

    # Database (SQLite by default for zero-config local runs)
    database_url: str = "sqlite:///./data/opendoc.db"

    # Upload limits (Master Plan §10.2 Stage A / §17.2)
    max_upload_bytes: int = 50 * 1024 * 1024
    max_pages: int = 300
    allowed_mime_types: tuple[str, ...] = (
        "application/pdf",
        "image/png",
        "image/jpeg",
    )
    allowed_extensions: tuple[str, ...] = (".pdf", ".png", ".jpg", ".jpeg")

    # Pipeline
    default_pipeline_profile: str = "balanced-v1"
    render_dpi: int = 200
    enable_ocr: bool = True
    ocr_language: str = "vie+eng"
    render_page_images: bool = False  # Persist rendered PNGs to object store (opt-in)

    # Worker
    worker_enabled: bool = True
    worker_poll_interval_seconds: float = 0.5
    worker_max_attempts: int = 3

    # Optional external provider (opt-in only)
    llm_provider: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_timeout_seconds: float = 30.0
    llm_max_tokens: int = 1024
    llm_temperature: float = 0.0
    llm_prompt_version: str = "kie-v1"
    # Optional extra request headers for the LLM provider (rarely used).
    llm_extra_headers: tuple[str, ...] = ()
    # Version tag for instruction/prompt packaging (feature-flag marker).
    llm_instruct_tag: str = "opendoc-llm-v1"

    # Phase 3 — rule-based classification (no network)
    classify_enabled: bool = True

    # Phase 3 — RAG / QA retrieval limits
    rag_top_k: int = 5
    rag_max_chunks: int = 5000
    qa_max_evidence: int = 8

    # Phase 3 — feedback retention (days)
    feedback_retention_days: int = 365

    # Rate limiting and storage quota (Master Plan §17.2)
    # 0 = unlimited. Enforced per process/worker (in-memory); multi-instance
    # deployments need a shared store, which is not implemented today.
    rate_limit_per_minute: int = 0
    storage_quota_bytes: int = 0  # 0 = unlimited

    # Message queue (optional; when unset, worker falls back to in-process polling)
    rabbitmq_url: str | None = None
    rabbitmq_queue: str = "opendoc.jobs"

    # TLS (optional; when unset, plain HTTP is used)
    tls_certfile: str | None = None
    tls_keyfile: str | None = None

    # Presigned upload URLs (opt-in)
    presign_enabled: bool = False
    presign_expiry_seconds: int = 900

    # At-rest encryption key (optional; when unset, objects are stored unencrypted)
    encryption_key: str | None = None

    # Per-workspace storage quota in bytes (None = unlimited)
    quota_bytes_per_workspace: int | None = None

    # Requests-per-minute limit (None = unlimited). Enforced per
    # process/worker (in-memory); multi-instance needs a shared store.
    rate_limit_rpm: int | None = None

    # Idempotency-key record TTL
    idempotency_ttl_seconds: int = 86400

    # CORS allowed origins (comma-separated). Plain string on purpose:
    # pydantic-settings JSON-parses complex env values and would reject
    # "http://a,http://b" if declared as list/tuple.
    cors_origins: str = "http://localhost:3000"

    def cors_origin_list(self) -> list[str]:
        """Parse ``cors_origins`` into a stripped, non-empty origin list."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings
