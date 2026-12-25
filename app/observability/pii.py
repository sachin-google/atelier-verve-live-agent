"""Two-tier PII and secret redaction for logging, tracing, and memory pipelines.

Tier 1 (synchronous, zero-latency):
    Deterministic regex scrubbing + sensitive-key masking used on hot paths
    such as ``structlog`` log processors, OpenTelemetry span attributes, and
    real-time Live Avatar streaming (never stalls fMP4 video delivery).

Tier 2 (asynchronous, Google Cloud Sensitive Data Protection / Cloud DLP):
    Calls ``google.cloud.dlp_v2.DlpServiceAsyncClient.deidentify_content``
    before persisting memories or conversation summaries, followed by a Tier 1
    pass to catch tokens/API keys. Falls back safely to Tier 1 if DLP is
    disabled, unconfigured, or transiently unavailable.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from typing import Any

from app.config import Settings, get_settings

_stdlib_logger = logging.getLogger("atelier_verve.pii")

DLP_INFO_TYPES: tuple[str, ...] = (
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CREDIT_CARD_NUMBER",
    "US_SOCIAL_SECURITY_NUMBER",
    "STREET_ADDRESS",
    "PASSPORT",
    "IBAN_CODE",
    "IP_ADDRESS",
    "DATE_OF_BIRTH",
)

_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "app_password",
        "secret",
        "signing_key",
        "session_signing_key",
        "api_key",
        "authorization",
        "cookie",
        "set-cookie",
        "token",
        "access_token",
        "refresh_token",
        "credit_card",
        "card_number",
        "cvv",
        "ssn",
    }
)

_BINARY_KEYS: frozenset[str] = frozenset(
    {
        "image_data",
        "image_base64",
        "audio_data",
        "audio_base64",
        "voice_sample_audio",
        "inline_data",
    }
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{8,}=*", re.IGNORECASE),
        "Bearer [REDACTED_SECRET]",
    ),
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
        ),
        "[REDACTED_SECRET]",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[REDACTED_SECRET]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "[REDACTED_SECRET]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_SECRET]"),
    (re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b"), "[REDACTED_SECRET]"),
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_CANDIDATE_RE = re.compile(
    r"(?<!\d)(?:[3456]\d{3}(?:[\s-]?\d{4}){2,3}|3[47]\d{2}[\s-]?\d{6}[\s-]?\d{5})(?!\d)"
)
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\w)"
)
_E164_PHONE_RE = re.compile(r"(?<!\w)\+\d{10,14}(?!\w)")
_STREET_ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+(?:[A-Z][a-zA-Z0-9.]*\s+){1,3}"
    r"(?:Street|St|Avenue|Ave|Boulevard|Blvd|Road|Rd|Lane|Ln|Drive|Dr|Court|Ct|Way)\b\.?",
)


def _passes_luhn(digits: str) -> bool:
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _replace_card(match: re.Match[str]) -> str:
    raw = match.group(0)
    digits = re.sub(r"[\s-]", "", raw)
    if 13 <= len(digits) <= 19 and (_passes_luhn(digits) or "-" in raw or " " in raw):
        return "[REDACTED_CREDIT_CARD]"
    return raw


def redact_text(text: str) -> str:
    """Synchronously scrubs common PII and credentials from a string."""
    if not text:
        return text
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", cleaned)
    cleaned = _CARD_CANDIDATE_RE.sub(_replace_card, cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _E164_PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _STREET_ADDRESS_RE.sub("[REDACTED_ADDRESS]", cleaned)
    return cleaned


def redact_object(
    value: Any,
    *,
    max_depth: int = 6,
    max_str_len: int = 1200,
) -> Any:
    """Recursively scrubs PII, secrets, and raw binary blobs from nested data."""
    if max_depth <= 0:
        return "<truncated>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<bytes:{len(value)}>"
    if isinstance(value, str):
        scrubbed = redact_text(value)
        if len(scrubbed) > max_str_len:
            return f"{scrubbed[:max_str_len]}...<truncated:{len(scrubbed)}>"
        return scrubbed
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            lowered = key_str.lower()
            if lowered in _SENSITIVE_KEYS:
                out[key_str] = "[REDACTED]"
            elif lowered in _BINARY_KEYS:
                size = len(v) if hasattr(v, "__len__") else 0
                out[key_str] = f"<media:{size}>"
            else:
                out[key_str] = redact_object(
                    v, max_depth=max_depth - 1, max_str_len=max_str_len
                )
        return out
    if isinstance(value, (list, tuple)):
        return [
            redact_object(item, max_depth=max_depth - 1, max_str_len=max_str_len)
            for item in value
        ]
    return redact_text(str(value))[:max_str_len]


class PiiRedactor:
    """Two-tier PII redactor combining Cloud DLP (async) and regex (sync)."""

    def __init__(
        self,
        *,
        dlp_enabled: bool = False,
        project_id: str = "",
        timeout_seconds: float = 4.0,
        dlp_client: Any | None = None,
    ) -> None:
        self.dlp_enabled = bool(dlp_enabled and project_id)
        self.project_id = project_id
        self.timeout_seconds = timeout_seconds
        self._dlp_client = dlp_client

    def _get_dlp_client(self) -> Any:
        if self._dlp_client is None:
            from google.cloud import dlp_v2

            self._dlp_client = dlp_v2.DlpServiceAsyncClient()
        return self._dlp_client

    def redact_sync(self, text: str) -> str:
        """Fast synchronous redaction suitable for logs and live-stream paths."""
        return redact_text(text)

    async def redact_async(self, text: str) -> tuple[str, str]:
        """Scrubs text via Cloud DLP (when enabled) plus regex defense-in-depth.

        Returns:
            A ``(redacted_text, method)`` tuple where ``method`` is
            ``"cloud_dlp+regex"``, ``"regex_fallback"``, or ``"regex"``.
        """
        if not text:
            return text, "none"
        if not self.dlp_enabled:
            return redact_text(text), "regex"

        try:
            from google.cloud import dlp_v2

            client = self._get_dlp_client()
            request = dlp_v2.DeidentifyContentRequest(
                parent=f"projects/{self.project_id}/locations/global",
                inspect_config=dlp_v2.InspectConfig(
                    info_types=[dlp_v2.InfoType(name=name) for name in DLP_INFO_TYPES],
                    min_likelihood=dlp_v2.Likelihood.LIKELY,
                    include_quote=False,
                ),
                deidentify_config=dlp_v2.DeidentifyConfig(
                    info_type_transformations=dlp_v2.InfoTypeTransformations(
                        transformations=[
                            dlp_v2.InfoTypeTransformations.InfoTypeTransformation(
                                primitive_transformation=dlp_v2.PrimitiveTransformation(
                                    replace_with_info_type_config=dlp_v2.ReplaceWithInfoTypeConfig()
                                )
                            )
                        ]
                    )
                ),
                item=dlp_v2.ContentItem(value=text),
            )
            response = await asyncio.wait_for(
                client.deidentify_content(request=request),
                timeout=self.timeout_seconds,
            )
            dlp_text = response.item.value
            return redact_text(dlp_text), "cloud_dlp+regex"
        except Exception as exc:
            # Never log the raw text on DLP failure.
            _stdlib_logger.warning(
                "Cloud DLP deidentify_content failed (%s); falling back to regex scrubber.",
                type(exc).__name__,
            )
            return redact_text(text), "regex_fallback"


@functools.lru_cache(maxsize=1)
def _get_default_pii_redactor() -> PiiRedactor:
    cfg = get_settings()
    return PiiRedactor(
        dlp_enabled=cfg.dlp_enabled,
        project_id=cfg.resolved_project_id,
    )


def get_pii_redactor(settings: Settings | None = None) -> PiiRedactor:
    """Returns a :class:`PiiRedactor` (cached for default process-wide settings)."""
    if settings is not None:
        return PiiRedactor(
            dlp_enabled=settings.dlp_enabled,
            project_id=settings.resolved_project_id,
        )
    return _get_default_pii_redactor()
