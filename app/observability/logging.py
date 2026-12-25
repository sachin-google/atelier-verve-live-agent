"""Structured JSON logging (Cloud Logging compatible) with PII scrubbing.

Uses ``structlog`` to emit single-line JSON records enriched with:
- ``severity`` (mapped for Google Cloud Logging)
- ``timestamp`` (ISO-8601 UTC)
- ``trace_id``, ``span_id``, and ``logging.googleapis.com/trace`` when an
  OpenTelemetry span is active
- Context-bound metadata (``session_id``, ``client_id``, ``agent_name``,
  ``invocation_id``, ``correlation_id``)
- Automatic synchronous PII/secret redaction across every log field.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from opentelemetry import trace

from app.observability.pii import redact_object

_SKIP_REDACT_KEYS: frozenset[str] = frozenset(
    {
        "timestamp",
        "level",
        "severity",
        "logger",
        "trace_id",
        "span_id",
        "logging.googleapis.com/trace",
        "logging.googleapis.com/spanId",
        "logging.googleapis.com/trace_sampled",
        "service",
    }
)

_CONFIGURED_PROJECT_ID = ""
_CONFIGURED_SERVICE = "atelier-verve-live-agent"


def _add_cloud_logging_fields(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    level = str(event_dict.get("level", "info")).upper()
    event_dict["severity"] = level
    event_dict.setdefault("service", _CONFIGURED_SERVICE)

    span = trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is not None and ctx.is_valid:
        trace_id = f"{ctx.trace_id:032x}"
        span_id = f"{ctx.span_id:016x}"
        event_dict["trace_id"] = trace_id
        event_dict["span_id"] = span_id
        event_dict["logging.googleapis.com/spanId"] = span_id
        event_dict["logging.googleapis.com/trace_sampled"] = bool(
            ctx.trace_flags.sampled
        )
        if _CONFIGURED_PROJECT_ID:
            event_dict["logging.googleapis.com/trace"] = (
                f"projects/{_CONFIGURED_PROJECT_ID}/traces/{trace_id}"
            )
    return event_dict


def _redact_event_dict(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    scrubbed: dict[str, Any] = {}
    for key, value in event_dict.items():
        if key in _SKIP_REDACT_KEYS:
            scrubbed[key] = value
        else:
            scrubbed[key] = redact_object({key: value})[key]
    return scrubbed


def configure_logging(
    *,
    level: str = "INFO",
    project_id: str = "",
    service_name: str = "atelier-verve-live-agent",
    stream: Any | None = None,
) -> None:
    """Configures ``structlog`` and stdlib logging for JSON output with PII scrubbing."""
    global _CONFIGURED_PROJECT_ID, _CONFIGURED_SERVICE
    _CONFIGURED_PROJECT_ID = project_id
    _CONFIGURED_SERVICE = service_name

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _add_cloud_logging_fields,
        _redact_event_dict,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(sort_keys=False),
        ],
    )

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(numeric_level)

    # Keep ADK/GenAI/websockets at INFO+ so raw fMP4/avatar/voice bytes are never dumped.
    for noisy in ("google_adk", "google.genai", "websockets", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(max(numeric_level, logging.INFO))


def get_logger(name: str = "atelier_verve") -> structlog.stdlib.BoundLogger:
    """Returns a structured JSON logger bound to ``name``."""
    return structlog.get_logger(name)
