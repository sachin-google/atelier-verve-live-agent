"""Centralized, environment-driven configuration for Atelier Verve.

Contains zero hardcoded credentials, project identifiers, or internal endpoints.
All runtime secrets are resolved separately via :mod:`app.secrets`.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parent
FRONTEND_DIR = REPO_ROOT / "frontend"
ASSETS_DIR = FRONTEND_DIR / "assets"

# Public GA endpoints & strict allowlists (prevents SSRF and invalid setup calls).
ALLOWED_LIVE_LOCATIONS: frozenset[str] = frozenset(
    {"us-central1", "us", "eu", "asia-south1"}
)
ALLOWED_MODEL_LOCATIONS: frozenset[str] = frozenset(
    {"global", "us", "eu", "us-central1", "asia-south1"}
)
BUILTIN_AVATARS: tuple[str, ...] = (
    "Ben",
    "Jay",
    "Kai",
    "Leo",
    "Paul",
    "Sam",
    "Kira",
    "Piper",
    "Ingrid",
    "Vera",
    "Carmen",
)
BUILTIN_VOICES: tuple[str, ...] = (
    "Puck",
    "Charon",
    "Fenrir",
    "Orus",
    "Aoede",
    "Kore",
    "Zephyr",
    "Leda",
)
PRESET_AVATAR_FILES: dict[str, dict[str, str]] = {
    "julian_stylist": {
        "filename": "julian_stylist.png",
        "label": "Julian — Synthetic Atelier Portrait",
        "subtitle": "704x1280 RGB PNG • Charcoal Blazer (Custom Avatar, allowlist-gated)",
    }
}

APP_NAME = "app"
ROOT_AGENT_NAME = "stylist_coordinator"
AUTH_COOKIE_NAME = "atelier_verve_session"


class Settings(BaseSettings):
    """Validated application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Google Cloud & Gen AI ---
    google_cloud_project: str = Field(default="")
    google_cloud_location: str = Field(default="global")
    google_genai_use_enterprise: bool = Field(default=True)
    live_model_location: str = Field(default="us-central1")
    embedding_location: str = Field(default="us-central1")
    gcp_region: str = Field(default="us-central1")

    # --- Strategic Model Routing (public GA, env-overridable) ---
    live_model_id: str = Field(default="gemini-3.8-live")
    fast_model_id: str = Field(default="gemini-4-hydrogen")
    planning_model_id: str = Field(default="gemini-4-neon")
    lightweight_model_id: str = Field(default="gemini-3.5-flash-lite")
    embedding_model_id: str = Field(default="gemini-embedding-001")
    embedding_dimension: int = Field(default=768, ge=128, le=3072)
    live_api_version: Literal["v1", "v1beta1"] = Field(default="v1")

    # --- Authentication & Secret Manager (no default secret values) ---
    auth_required: bool = Field(default=True)
    app_password: str = Field(default="", repr=False)
    session_signing_key: str = Field(default="", repr=False)
    app_password_secret_id: str = Field(default="")
    session_signing_key_secret_id: str = Field(default="")
    session_cookie_ttl_seconds: int = Field(default=86400 * 7, ge=300, le=86400 * 30)

    # --- Persistence & Memory ---
    storage_backend: Literal["sqlite", "firestore"] = Field(default="sqlite")
    sqlite_db_path: str = Field(default=".data/atelier_verve.db")
    firestore_database: str = Field(default="atelier-verve")

    session_backend: Literal["database", "agent_engine"] = Field(default="database")
    database_url: str = Field(default="sqlite+aiosqlite:///.data/adk_sessions.db")
    memory_backend: Literal["sqlite", "memory_bank"] = Field(default="sqlite")
    agent_engine_id: str = Field(default="")
    agent_engine_location: str = Field(default="us-central1")
    agent_engine_display_name: str = Field(default="atelier-verve-live-agent")

    embedding_mode: Literal["auto", "vertex", "local"] = Field(default="auto")

    # --- Context Compaction & Async Memory ---
    compaction_interval: int = Field(default=6, ge=2, le=50)
    compaction_overlap_size: int = Field(default=2, ge=0, le=20)
    compaction_token_threshold: int = Field(default=24000, ge=2000, le=128000)
    compaction_event_retention_size: int = Field(default=8, ge=2, le=50)
    live_compression_trigger_tokens: int = Field(default=32000, ge=5000, le=128000)
    live_compression_target_tokens: int = Field(default=16000, ge=1000, le=128000)
    memory_worker_enabled: bool = Field(default=True)
    memory_worker_queue_size: int = Field(default=128, ge=4, le=2048)

    # --- Guardrails & PII Redaction ---
    model_armor_template_name: str = Field(default="")
    model_armor_block_on_failure: bool = Field(default=True)
    dlp_enabled: bool = Field(default=False)
    max_discount_percent: int = Field(default=30, ge=5, le=50)
    hitl_discount_threshold_percent: int = Field(default=15, ge=0, le=50)
    max_item_quantity: int = Field(default=5, ge=1, le=20)
    max_tool_calls_per_invocation: int = Field(default=16, ge=4, le=64)

    # --- Observability & Tracing ---
    log_level: str = Field(default="INFO")
    trace_exporter: Literal["none", "console", "otlp", "cloud_trace"] = Field(
        default="none"
    )
    otel_service_name: str = Field(default="atelier-verve-live-agent")
    otel_exporter_otlp_endpoint: str = Field(default="")

    # --- Live Avatar & Server ---
    port: int = Field(default=8080, ge=1, le=65535)
    default_avatar_name: str = Field(default="Ben")
    default_voice_name: str = Field(default="Puck")
    default_language_code: str = Field(default="en-US")
    enable_custom_media_upload: bool = Field(default=True)
    custom_media_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    allowed_origins: str = Field(default="")

    @field_validator("live_model_location")
    @classmethod
    def _validate_live_location(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ALLOWED_LIVE_LOCATIONS:
            allowed = ", ".join(sorted(ALLOWED_LIVE_LOCATIONS))
            raise ValueError(
                f"Unsupported LIVE_MODEL_LOCATION '{value}'. Allowed: {allowed}."
            )
        return normalized

    @field_validator("default_avatar_name")
    @classmethod
    def _validate_avatar(cls, value: str) -> str:
        if value not in BUILTIN_AVATARS:
            raise ValueError(
                f"Unsupported DEFAULT_AVATAR_NAME '{value}'. "
                f"Allowed: {', '.join(BUILTIN_AVATARS)}."
            )
        return value

    @field_validator("default_voice_name")
    @classmethod
    def _validate_voice(cls, value: str) -> str:
        if value not in BUILTIN_VOICES:
            raise ValueError(
                f"Unsupported DEFAULT_VOICE_NAME '{value}'. "
                f"Allowed: {', '.join(BUILTIN_VOICES)}."
            )
        return value

    @property
    def resolved_project_id(self) -> str:
        """Returns configured project ID or falls back to standard GCP env vars."""
        return (
            self.google_cloud_project.strip()
            or os.environ.get("GCP_PROJECT_ID", "").strip()
            or os.environ.get("GCLOUD_PROJECT", "").strip()
        )

    @property
    def cors_origins(self) -> list[str]:
        """Returns validated explicit CORS origins (never permits wildcard '*')."""
        origins = [
            item.strip().rstrip("/")
            for item in self.allowed_origins.split(",")
            if item.strip() and item.strip() != "*"
        ]
        return origins

    def apply_privacy_env_defaults(self) -> None:
        """Ensures raw unredacted message content is excluded from OTel spans."""
        os.environ.setdefault("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "false")
        os.environ.setdefault(
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "NO_CONTENT"
        )
        if self.google_genai_use_enterprise:
            os.environ.setdefault("GOOGLE_GENAI_USE_ENTERPRISE", "true")
        if self.resolved_project_id:
            os.environ.setdefault("GOOGLE_CLOUD_PROJECT", self.resolved_project_id)
        os.environ.setdefault("GOOGLE_CLOUD_LOCATION", self.google_cloud_location)


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Returns the cached process-wide :class:`Settings` instance."""
    settings = Settings()
    settings.apply_privacy_env_defaults()
    return settings


def reset_settings_cache() -> None:
    """Clears the cached settings (used in tests and config reloads)."""
    get_settings.cache_clear()
