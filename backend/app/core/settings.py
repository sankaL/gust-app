from __future__ import annotations

from functools import lru_cache
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.input_safety import (
    DEFAULT_ALLOWED_AUDIO_CONTENT_TYPES,
    DEFAULT_MAX_AUDIO_UPLOAD_BYTES,
    MAX_GROUP_DESCRIPTION_CHARS,
    MAX_TASK_DESCRIPTION_CHARS,
    MAX_TITLE_CHARS,
    MAX_TRANSCRIPT_CHARS,
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(validation_alias=AliasChoices("APP_ENV"))
    gust_dev_mode: bool = Field(
        default=False,
        validation_alias=AliasChoices("GUST_DEV_MODE"),
    )
    database_url: str = Field(validation_alias=AliasChoices("DATABASE_URL"))
    db_null_pool: bool = Field(
        default=False,
        validation_alias=AliasChoices("DB_NULL_POOL"),
    )
    migration_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("MIGRATION_DATABASE_URL"),
    )
    required_alembic_revision: str = Field(
        default="0021_ios_capture_delivery",
        validation_alias=AliasChoices("REQUIRED_ALEMBIC_REVISION"),
    )
    run_startup_checks: bool = Field(
        default=True,
        validation_alias=AliasChoices("RUN_STARTUP_CHECKS"),
    )
    log_level: str = Field(default="INFO", validation_alias=AliasChoices("LOG_LEVEL"))
    enforce_origin_checks: bool = Field(
        default=True,
        validation_alias=AliasChoices("ENFORCE_ORIGIN_CHECKS"),
    )
    frontend_app_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("FRONTEND_APP_URL"),
    )
    backend_public_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("BACKEND_PUBLIC_URL"),
    )
    railway_private_domain: str | None = Field(
        default=None,
        validation_alias=AliasChoices("RAILWAY_PRIVATE_DOMAIN"),
    )
    railway_public_domain: str | None = Field(
        default=None,
        validation_alias=AliasChoices("RAILWAY_PUBLIC_DOMAIN"),
    )
    railway_service_backend_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("RAILWAY_SERVICE_BACKEND_URL"),
    )
    railway_service_frontend_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("RAILWAY_SERVICE_FRONTEND_URL"),
    )
    railway_static_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("RAILWAY_STATIC_URL"),
    )
    supabase_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_URL"),
    )
    supabase_anon_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_ANON_KEY"),
    )
    local_dev_auth_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices("LOCAL_DEV_AUTH_SECRET"),
    )
    session_cookie_secure: bool = Field(
        default=True,
        validation_alias=AliasChoices("SESSION_COOKIE_SECURE"),
    )
    session_cookie_domain: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SESSION_COOKIE_DOMAIN"),
    )
    trusted_hosts: tuple[str, ...] = Field(
        default=(),
        validation_alias=AliasChoices("TRUSTED_HOSTS"),
    )
    extra_allowed_origins: tuple[str, ...] = Field(
        default=(),
        validation_alias=AliasChoices("EXTRA_ALLOWED_ORIGINS"),
    )
    max_transcript_chars: int = Field(
        default=MAX_TRANSCRIPT_CHARS,
        validation_alias=AliasChoices("MAX_TRANSCRIPT_CHARS"),
    )
    max_title_chars: int = Field(
        default=MAX_TITLE_CHARS,
        validation_alias=AliasChoices("MAX_TITLE_CHARS"),
    )
    max_task_description_chars: int = Field(
        default=MAX_TASK_DESCRIPTION_CHARS,
        validation_alias=AliasChoices("MAX_TASK_DESCRIPTION_CHARS"),
    )
    max_group_description_chars: int = Field(
        default=MAX_GROUP_DESCRIPTION_CHARS,
        validation_alias=AliasChoices("MAX_GROUP_DESCRIPTION_CHARS"),
    )
    max_audio_upload_bytes: int = Field(
        default=DEFAULT_MAX_AUDIO_UPLOAD_BYTES,
        validation_alias=AliasChoices("MAX_AUDIO_UPLOAD_BYTES"),
    )
    allowed_audio_content_types: tuple[str, ...] = Field(
        default=DEFAULT_ALLOWED_AUDIO_CONTENT_TYPES,
        validation_alias=AliasChoices("ALLOWED_AUDIO_CONTENT_TYPES"),
    )
    rate_limit_public_get_ip: str = Field(
        default="120/60",
        validation_alias=AliasChoices("RATE_LIMIT_PUBLIC_GET_IP"),
    )
    rate_limit_unauthenticated_write_ip: str = Field(
        default="60/60,600/3600",
        validation_alias=AliasChoices("RATE_LIMIT_UNAUTHENTICATED_WRITE_IP"),
    )
    rate_limit_internal_job_ip: str = Field(
        default="10/60,100/3600",
        validation_alias=AliasChoices("RATE_LIMIT_INTERNAL_JOB_IP"),
    )
    rate_limit_authenticated_get_user: str = Field(
        default="120/60",
        validation_alias=AliasChoices("RATE_LIMIT_AUTHENTICATED_GET_USER"),
    )
    rate_limit_authenticated_write_user: str = Field(
        default="30/60,300/3600",
        validation_alias=AliasChoices("RATE_LIMIT_AUTHENTICATED_WRITE_USER"),
    )
    rate_limit_auth_entry_ip: str = Field(
        default="10/600,50/3600",
        validation_alias=AliasChoices("RATE_LIMIT_AUTH_ENTRY_IP"),
    )
    rate_limit_capture_voice_user: str = Field(
        default="3/60,12/600,40/86400",
        validation_alias=AliasChoices("RATE_LIMIT_CAPTURE_VOICE_USER"),
    )
    rate_limit_capture_voice_ip: str = Field(
        default="10/600,100/86400",
        validation_alias=AliasChoices("RATE_LIMIT_CAPTURE_VOICE_IP"),
    )
    rate_limit_capture_text_user: str = Field(
        default="6/60,20/600,80/86400",
        validation_alias=AliasChoices("RATE_LIMIT_CAPTURE_TEXT_USER"),
    )
    rate_limit_capture_text_ip: str = Field(
        default="20/600,150/86400",
        validation_alias=AliasChoices("RATE_LIMIT_CAPTURE_TEXT_IP"),
    )
    rate_limit_capture_submit_user: str = Field(
        default="4/60,15/600,60/86400",
        validation_alias=AliasChoices("RATE_LIMIT_CAPTURE_SUBMIT_USER"),
    )
    rate_limit_capture_submit_ip: str = Field(
        default="15/600,120/86400",
        validation_alias=AliasChoices("RATE_LIMIT_CAPTURE_SUBMIT_IP"),
    )
    rate_limit_mcp_ip: str = Field(
        default="300/60,3000/3600",
        validation_alias=AliasChoices("RATE_LIMIT_MCP_IP"),
    )
    rate_limit_mcp_read_token: str = Field(
        default="120/60",
        validation_alias=AliasChoices("RATE_LIMIT_MCP_READ_TOKEN"),
    )
    rate_limit_mcp_write_token: str = Field(
        default="30/60,500/86400",
        validation_alias=AliasChoices("RATE_LIMIT_MCP_WRITE_TOKEN"),
    )
    # Agent access over MCP. Off by default: when false, /mcp is not mounted and Settings
    # reports agent access as unavailable.
    mcp_server_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("MCP_SERVER_ENABLED"),
    )
    # Public URL of the MCP endpoint, for example https://api.gustapp.ca/mcp. It is shown in
    # Settings and named in the 401 challenge and protected-resource metadata.
    mcp_public_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("MCP_PUBLIC_URL"),
    )
    mcp_audit_retention_days: int = Field(
        default=90,
        gt=0,
        validation_alias=AliasChoices("MCP_AUDIT_RETENTION_DAYS"),
    )
    capture_retention_days: int = Field(
        default=7,
        validation_alias=AliasChoices("CAPTURE_RETENTION_DAYS"),
    )
    elevenlabs_api_key: SecretStr | None = None
    enable_muse_extraction: bool = False
    apns_team_id: str | None = None
    apns_key_id: str | None = None
    apns_private_key: SecretStr | None = None
    apns_token_encryption_key: SecretStr | None = None
    apns_topic: str = "ca.gustapp.ios"
    combined_worker_enabled: bool = False

    openrouter_transcription_url: str = Field(
        default="https://openrouter.ai/api/v1/audio/transcriptions",
        validation_alias=AliasChoices("OPENROUTER_TRANSCRIPTION_URL"),
    )
    openrouter_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENROUTER_API_KEY"),
    )
    transcription_model: str = Field(
        default="mistralai/voxtral-mini-transcribe-3-0",
        validation_alias=AliasChoices("TRANSCRIPTION_MODEL"),
    )
    transcription_timeout_seconds: float = Field(
        default=20.0,
        gt=0,
        validation_alias=AliasChoices("TRANSCRIPTION_TIMEOUT_SECONDS"),
    )
    # OpenRouter's Anthropic-compatible Messages API; the Anthropic SDK appends /v1/messages.
    extraction_base_url: str = Field(
        default="https://openrouter.ai/api",
        validation_alias=AliasChoices("EXTRACTION_BASE_URL"),
    )
    extraction_model: str = Field(
        default="anthropic/claude-haiku-5.5",
        validation_alias=AliasChoices("EXTRACTION_MODEL"),
    )
    # OpenRouter providers tried first, in order; others remain as fallbacks.
    extraction_provider_order: Annotated[tuple[str, ...], NoDecode] = Field(
        default=("anthropic",),
        validation_alias=AliasChoices("EXTRACTION_PROVIDER_ORDER"),
    )
    extraction_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        validation_alias=AliasChoices("EXTRACTION_TIMEOUT_SECONDS"),
    )
    extraction_max_output_tokens: int = Field(
        default=2048,
        gt=0,
        validation_alias=AliasChoices("EXTRACTION_MAX_OUTPUT_TOKENS"),
    )
    resend_api_url: str = Field(
        default="https://api.resend.com/emails",
        validation_alias=AliasChoices("RESEND_API_URL"),
    )
    resend_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("RESEND_API_KEY"),
    )
    resend_from_email: str | None = Field(
        default=None,
        validation_alias=AliasChoices("RESEND_FROM_EMAIL"),
    )
    internal_job_shared_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices("INTERNAL_JOB_SHARED_SECRET"),
    )
    reminder_batch_size: int = Field(
        default=50,
        validation_alias=AliasChoices("REMINDER_BATCH_SIZE"),
    )
    reminder_claim_timeout_seconds: int = Field(
        default=600,
        validation_alias=AliasChoices("REMINDER_CLAIM_TIMEOUT_SECONDS"),
    )
    reminder_request_timeout_seconds: float = Field(
        default=10.0,
        validation_alias=AliasChoices("REMINDER_REQUEST_TIMEOUT_SECONDS"),
    )
    pushover_notifications_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("PUSHOVER_NOTIFICATIONS_ENABLED"),
    )
    pushover_app_token: str | None = Field(
        default=None,
        validation_alias=AliasChoices("PUSHOVER_APP_TOKEN"),
    )
    pushover_subscription_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("PUSHOVER_SUBSCRIPTION_URL"),
    )
    pushover_credential_encryption_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("PUSHOVER_CREDENTIAL_ENCRYPTION_KEY"),
    )
    # Retired keys, still accepted for decryption while a key rotation is in progress.
    pushover_previous_credential_encryption_keys: Annotated[tuple[str, ...], NoDecode] = Field(
        default=(),
        validation_alias=AliasChoices("PUSHOVER_PREVIOUS_CREDENTIAL_ENCRYPTION_KEYS"),
    )
    pushover_api_url: str = Field(
        default="https://api.pushover.net/1",
        validation_alias=AliasChoices("PUSHOVER_API_URL"),
    )
    pushover_request_timeout_seconds: float = Field(
        default=10.0,
        validation_alias=AliasChoices("PUSHOVER_REQUEST_TIMEOUT_SECONDS"),
    )

    @model_validator(mode="after")
    def _reject_production_dev_mode(self) -> Settings:
        if self.app_env.strip().lower() == "production" and self.gust_dev_mode:
            raise ValueError("GUST_DEV_MODE must be disabled in production.")
        return self

    @model_validator(mode="after")
    def _require_mcp_public_url(self) -> Settings:
        if not self.mcp_server_enabled:
            return self
        url = self.resolved_mcp_public_url
        if not url:
            raise ValueError("MCP_PUBLIC_URL is required when MCP_SERVER_ENABLED is true.")
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("MCP_PUBLIC_URL must be an absolute http(s) URL.")
        if parsed.path.rstrip("/") != "/mcp" or parsed.query or parsed.fragment:
            raise ValueError("MCP_PUBLIC_URL must point at the /mcp endpoint.")
        if self.app_env.strip().lower() == "production" and parsed.scheme != "https":
            raise ValueError("MCP_PUBLIC_URL must use https in production.")
        return self

    @property
    def resolved_mcp_public_url(self) -> str | None:
        """The MCP endpoint URL. Production must set MCP_PUBLIC_URL explicitly."""
        if self.mcp_public_url:
            return self.mcp_public_url.strip().rstrip("/")
        if self.app_env.strip().lower() == "production" or not self.backend_public_url:
            return None
        return f"{self.backend_public_url.strip().rstrip('/')}/mcp"

    @property
    def alembic_database_url(self) -> str:
        return self.migration_database_url or self.database_url

    @field_validator(
        "trusted_hosts",
        "extra_allowed_origins",
        "extraction_provider_order",
        "pushover_previous_credential_encryption_keys",
        mode="before",
    )
    @classmethod
    def _split_csv_tuple(
        cls,
        value: str | tuple[str, ...] | list[str] | None,
    ) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, tuple):
            return tuple(item.strip() for item in value if item and item.strip())
        if isinstance(value, list):
            return tuple(item.strip() for item in value if item and item.strip())
        return tuple(item.strip() for item in value.split(",") if item.strip())

    @field_validator("allowed_audio_content_types", mode="before")
    @classmethod
    def _split_audio_types(
        cls,
        value: str | tuple[str, ...] | list[str] | None,
    ) -> tuple[str, ...]:
        if value is None:
            return DEFAULT_ALLOWED_AUDIO_CONTENT_TYPES
        if isinstance(value, tuple):
            return value
        if isinstance(value, list):
            return tuple(value)
        return tuple(item.strip() for item in value.split(",") if item.strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
