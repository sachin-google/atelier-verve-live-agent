"""Fail-closed secret resolution backed by Google Cloud Secret Manager.

Secrets are resolved from:
1. Google Cloud Secret Manager when ``*_SECRET_ID`` is configured (supports
   either a short secret ID within ``GOOGLE_CLOUD_PROJECT`` or a full
   ``projects/<project>/secrets/<name>/versions/<version>`` resource path).
2. Runtime environment variables (such as Cloud Run Secret Manager volume/env
   bindings via ``secret_key_ref`` or a local, gitignored ``.env`` file).

No hardcoded fallback passwords, API keys, or signing salts exist anywhere in
this module. When ``AUTH_REQUIRED=true`` and a required secret is missing or
weak, :class:`SecretConfigurationError` is raised at startup.
"""

from __future__ import annotations

import secrets as stdlib_secrets
from dataclasses import dataclass
from typing import Any

from app.config import Settings

_DISALLOWED_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "changeme",
        "change-me",
        "password",
        "secret",
        "your-password",
        "your-secret",
        "replace-me",
        "placeholder",
    }
)
MIN_SIGNING_KEY_LENGTH = 16


class SecretConfigurationError(RuntimeError):
    """Raised when a required secret is missing, invalid, or cannot be loaded."""


@dataclass(frozen=True)
class AuthSecrets:
    """Resolved authentication secrets held in memory (never logged or repr'd)."""

    app_password: str
    session_signing_key: bytes
    source: str

    def __repr__(self) -> str:
        return f"AuthSecrets(source={self.source!r}, values=<redacted>)"


def normalize_secret_version_name(secret_id: str, project_id: str) -> str:
    """Normalizes a short or partial Secret Manager identifier to a version path."""
    cleaned = secret_id.strip()
    if not cleaned:
        raise SecretConfigurationError("Secret identifier must not be empty.")
    if cleaned.startswith("projects/"):
        if "/versions/" in cleaned:
            return cleaned
        return f"{cleaned.rstrip('/')}/versions/latest"
    if not project_id:
        raise SecretConfigurationError(
            f"Cannot resolve short Secret Manager ID '{cleaned}' without "
            "GOOGLE_CLOUD_PROJECT set."
        )
    return f"projects/{project_id}/secrets/{cleaned}/versions/latest"


def fetch_secret_from_manager(
    secret_id: str,
    project_id: str,
    *,
    client: Any | None = None,
) -> str:
    """Fetches and UTF-8 decodes a secret payload from Google Cloud Secret Manager."""
    resource_name = normalize_secret_version_name(secret_id, project_id)
    try:
        if client is None:
            from google.cloud import secretmanager

            client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(request={"name": resource_name})
        payload = response.payload.data.decode("utf-8").strip()
    except SecretConfigurationError:
        raise
    except Exception as exc:
        raise SecretConfigurationError(
            f"Failed to access Secret Manager resource '{resource_name}': "
            f"{type(exc).__name__}. Verify IAM role roles/secretmanager.secretAccessor "
            "and that the secret version exists."
        ) from exc

    if not payload:
        raise SecretConfigurationError(
            f"Secret Manager resource '{resource_name}' returned an empty payload."
        )
    return payload


def _resolve_single(
    *,
    name: str,
    secret_id: str,
    env_value: str,
    project_id: str,
    client: Any | None,
) -> tuple[str, str]:
    if secret_id.strip():
        return (
            fetch_secret_from_manager(secret_id, project_id, client=client),
            "secret_manager",
        )
    cleaned = env_value.strip()
    if cleaned:
        return cleaned, "env"
    raise SecretConfigurationError(
        f"Missing required secret '{name}'. Configure {name}_SECRET_ID for Google "
        f"Cloud Secret Manager or inject {name} via a Secret Manager-backed "
        "environment variable (or local .env for development)."
    )


def resolve_auth_secrets(
    settings: Settings,
    *,
    client: Any | None = None,
) -> AuthSecrets:
    """Resolves and validates authentication secrets, failing closed if invalid."""
    if not settings.auth_required:
        # Ephemeral per-process key solely for signing internal tokens when auth is
        # explicitly disabled in local development or automated tests.
        return AuthSecrets(
            app_password="",
            session_signing_key=stdlib_secrets.token_bytes(32),
            source="disabled_ephemeral",
        )

    project_id = settings.resolved_project_id
    password, pw_source = _resolve_single(
        name="APP_PASSWORD",
        secret_id=settings.app_password_secret_id,
        env_value=settings.app_password,
        project_id=project_id,
        client=client,
    )
    signing_key, key_source = _resolve_single(
        name="SESSION_SIGNING_KEY",
        secret_id=settings.session_signing_key_secret_id,
        env_value=settings.session_signing_key,
        project_id=project_id,
        client=client,
    )

    if password.lower() in _DISALLOWED_PLACEHOLDERS:
        raise SecretConfigurationError(
            "APP_PASSWORD matches a disallowed placeholder value. "
            "Generate a strong random secret and store it in Secret Manager."
        )
    if (
        len(signing_key) < MIN_SIGNING_KEY_LENGTH
        or signing_key.lower() in _DISALLOWED_PLACEHOLDERS
    ):
        raise SecretConfigurationError(
            f"SESSION_SIGNING_KEY must be at least {MIN_SIGNING_KEY_LENGTH} characters "
            "and must not be a placeholder value."
        )

    source = (
        "secret_manager"
        if "secret_manager" in (pw_source, key_source)
        else "env_injected"
    )
    return AuthSecrets(
        app_password=password,
        session_signing_key=signing_key.encode("utf-8"),
        source=source,
    )
