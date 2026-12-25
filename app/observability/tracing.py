"""OpenTelemetry distributed tracing with Cloud Trace, OTLP, and local modes.

Links spans end-to-end across HTTP/WebSocket ingress, ADK coordinator and
specialist agents, tool calls, guardrails, Cloud DLP redaction, Firestore/SQLite
persistence, and async memory consolidation. All custom span attributes are
scrubbed through :func:`app.observability.pii.redact_text` before attachment.
"""

from __future__ import annotations

import os
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from app.config import Settings
from app.observability.logging import get_logger
from app.observability.pii import redact_text

logger = get_logger("atelier_verve.tracing")

_PROVIDER: TracerProvider | None = None
_FASTAPI_INSTRUMENTED = False


def _build_exporter(settings: Settings) -> SpanExporter | None:
    mode = settings.trace_exporter
    if mode == "none":
        return None
    if mode == "console":
        return ConsoleSpanExporter()
    if mode == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        endpoint = settings.otel_exporter_otlp_endpoint.strip() or None
        return OTLPSpanExporter(endpoint=endpoint) if endpoint else OTLPSpanExporter()
    if mode == "cloud_trace":
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        project_id = settings.resolved_project_id or None
        return CloudTraceSpanExporter(project_id=project_id)
    return None


def configure_tracing(
    settings: Settings,
    *,
    fastapi_app: Any | None = None,
    custom_exporter: SpanExporter | None = None,
) -> TracerProvider:
    """Initializes the global OpenTelemetry ``TracerProvider`` and optional FastAPI hooks."""
    global _PROVIDER, _FASTAPI_INSTRUMENTED

    # Cloud Run only samples ~1 request/10s by default; keep every agent trace visible.
    os.environ.setdefault("OTEL_TRACES_SAMPLER", "always_on")
    os.environ.setdefault("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "false")
    os.environ.setdefault(
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "NO_CONTENT"
    )

    resource = Resource.create(
        {
            "service.name": settings.otel_service_name,
            "service.version": "0.1.0",
            "cloud.region": settings.gcp_region,
            "atelier.storage_backend": settings.storage_backend,
            "atelier.session_backend": settings.session_backend,
        }
    )

    provider = TracerProvider(resource=resource, sampler=ALWAYS_ON)
    if custom_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(custom_exporter))
    else:
        try:
            exporter = _build_exporter(settings)
            if exporter is not None:
                provider.add_span_processor(BatchSpanProcessor(exporter))
                logger.info(
                    "tracing.configured",
                    exporter=settings.trace_exporter,
                    service_name=settings.otel_service_name,
                )
        except Exception as exc:
            logger.warning(
                "tracing.exporter_fallback",
                requested_exporter=settings.trace_exporter,
                error_type=type(exc).__name__,
                message="Continuing with in-process TracerProvider without remote export.",
            )

    if _PROVIDER is None and not isinstance(
        trace.get_tracer_provider(), TracerProvider
    ):
        trace.set_tracer_provider(provider)
    _PROVIDER = provider

    if fastapi_app is not None and not _FASTAPI_INSTRUMENTED:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            FastAPIInstrumentor.instrument_app(
                fastapi_app,
                tracer_provider=provider,
                excluded_urls="health,healthz,frontend/.*",
            )
            _FASTAPI_INSTRUMENTED = True
        except Exception as exc:
            logger.warning(
                "tracing.fastapi_instrumentation_skipped",
                error_type=type(exc).__name__,
            )

    return provider


def get_tracer(name: str = "atelier_verve") -> trace.Tracer:
    """Returns an OpenTelemetry tracer bound to the active provider."""
    if _PROVIDER is not None:
        return _PROVIDER.get_tracer(name)
    return trace.get_tracer(name)


def set_redacted_attributes(span: trace.Span, attributes: dict[str, Any]) -> None:
    """Attaches PII-scrubbed, length-bounded attributes to an OpenTelemetry span."""
    if not span.is_recording():
        return
    for key, value in attributes.items():
        if value is None:
            continue
        if isinstance(value, (bool, int, float)):
            span.set_attribute(key, value)
        else:
            span.set_attribute(key, redact_text(str(value))[:512])


def shutdown_tracing() -> None:
    """Flushes and shuts down the active ``TracerProvider`` on exit."""
    global _PROVIDER
    if _PROVIDER is not None:
        try:
            _PROVIDER.force_flush(timeout_millis=3000)
            _PROVIDER.shutdown()
        except Exception:
            pass
        _PROVIDER = None
