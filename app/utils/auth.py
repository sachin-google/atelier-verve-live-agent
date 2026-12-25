"""HMAC-SHA256 signed expiring session cookies and client-handle sanitization."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

from app.secrets import AuthSecrets

_CLIENT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,47}$")
_TOKEN_VERSION = "v1"


def verify_password(candidate: str, auth_secrets: AuthSecrets) -> bool:
    """Constant-time password comparison against the resolved Secret Manager value."""
    if not auth_secrets.app_password or not candidate:
        return False
    return hmac.compare_digest(
        candidate.encode("utf-8"),
        auth_secrets.app_password.encode("utf-8"),
    )


def issue_session_token(
    auth_secrets: AuthSecrets,
    *,
    ttl_seconds: int = 86400 * 7,
    now: int | None = None,
) -> str:
    """Issues a signed, expiring session token (``v1.iat.exp.nonce.sig``)."""
    issued_at = int(time.time()) if now is None else int(now)
    expires_at = issued_at + int(ttl_seconds)
    nonce = secrets.token_urlsafe(16)
    payload = f"{_TOKEN_VERSION}.{issued_at}.{expires_at}.{nonce}"
    sig = hmac.new(
        auth_secrets.session_signing_key,
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(
    token: str,
    auth_secrets: AuthSecrets,
    *,
    now: int | None = None,
) -> bool:
    """Validates signature integrity and expiration of a session cookie token."""
    if not token:
        return False
    parts = token.split(".")
    if len(parts) != 5:
        return False
    version, iat_str, exp_str, nonce, provided_sig = parts
    if version != _TOKEN_VERSION or not nonce:
        return False
    try:
        expires_at = int(exp_str)
        int(iat_str)
    except ValueError:
        return False

    current = int(time.time()) if now is None else int(now)
    if current >= expires_at:
        return False

    payload = f"{version}.{iat_str}.{exp_str}.{nonce}"
    expected_sig = hmac.new(
        auth_secrets.session_signing_key,
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(provided_sig, expected_sig)


def sanitize_client_id(raw: str | None) -> str:
    """Validates and normalizes a synthetic client handle (no PII/path traversal)."""
    cleaned = (raw or "").strip().lower()
    if _CLIENT_ID_RE.match(cleaned):
        return cleaned
    return f"guest-{secrets.token_hex(4)}"
