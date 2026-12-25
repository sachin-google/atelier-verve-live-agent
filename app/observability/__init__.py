"""Observability package: PII redaction, structured JSON logging, and OpenTelemetry."""

from app.observability.logging import configure_logging, get_logger
from app.observability.pii import (
    PiiRedactor,
    get_pii_redactor,
    redact_object,
    redact_text,
)
from app.observability.tracing import (
    configure_tracing,
    get_tracer,
    set_redacted_attributes,
    shutdown_tracing,
)

__all__ = [
    "PiiRedactor",
    "configure_logging",
    "configure_tracing",
    "get_logger",
    "get_pii_redactor",
    "get_tracer",
    "redact_object",
    "redact_text",
    "set_redacted_attributes",
    "shutdown_tracing",
]
