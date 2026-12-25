"""Tests for structured JSON logging, PII/DLP redaction, audit plugin, and OTel."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.config import Settings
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
from app.plugins.audit import IntentOutcomeAuditPlugin
from app.plugins.guardrails import AtelierPolicyGuardrailPlugin


def test_sync_pii_and_secret_redaction_and_json_logging(
    test_settings: Settings,
) -> None:
    # Construct synthetic token fixtures dynamically to avoid triggering secret scanners.
    fake_gcp_key = "AIza" + "A" * 35
    fake_sk_key = "sk-" + "x" * 24
    fake_gh_key = "ghp_" + "y" * 24
    fake_oauth = "ya29." + "z" * 24
    fake_card = "4111-1111-" + "1111-1111"

    raw = (
        f"Email bob@example.com, phone 555-019-2834, SSN 123-45-6789, "
        f"card {fake_card}, addr 742 Evergreen Terrace Ave, "
        f"Bearer supersecrettoken12345, keys {fake_gcp_key} {fake_sk_key} "
        f"{fake_gh_key} {fake_oauth}"
    )
    cleaned = redact_text(raw)
    for sensitive in (
        "bob@example.com",
        "555-019-2834",
        "123-45-6789",
        fake_card,
        "742 Evergreen Terrace Ave",
        "supersecrettoken12345",
        fake_gcp_key,
        fake_sk_key,
        fake_gh_key,
        fake_oauth,
    ):
        assert sensitive not in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_PHONE]" in cleaned
    assert "[REDACTED_SSN]" in cleaned
    assert "[REDACTED_CREDIT_CARD]" in cleaned
    assert "[REDACTED_ADDRESS]" in cleaned
    assert "[REDACTED_SECRET]" in cleaned

    nested = redact_object(
        {
            "password": "my-password",
            "api_key": "abc",
            "image_base64": "A" * 100,
            "raw_bytes": b"\x00\x01\x02\x03",
            "note": "contact alice@example.com",
        }
    )
    assert nested["password"] == "[REDACTED]"
    assert nested["api_key"] == "[REDACTED]"
    assert nested["image_base64"] == "<media:100>"
    assert nested["raw_bytes"] == "<bytes:4>"
    assert nested["note"] == "contact [REDACTED_EMAIL]"

    # get_pii_redactor must accept an unhashable Settings instance without TypeError.
    redactor = get_pii_redactor(test_settings)
    assert redactor.dlp_enabled is False

    buf = io.StringIO()
    configure_logging(level="INFO", project_id="demo-proj", stream=buf)
    log = get_logger("atelier_verve.test")
    log.info("test.event", email="alice@example.com", password="hidden", count=3)
    record = json.loads(buf.getvalue().strip().splitlines()[-1])
    assert record["event"] == "test.event"
    assert record["severity"] == "INFO"
    assert record["email"] == "[REDACTED_EMAIL]"
    assert record["password"] == "[REDACTED]"
    assert record["count"] == 3


async def test_async_pii_redactor_cloud_dlp_and_fallback() -> None:
    fake_key = "AIza" + "B" * 35
    mock_client = AsyncMock()
    mock_client.deidentify_content.return_value = SimpleNamespace(
        item=SimpleNamespace(value=f"Contact [EMAIL_ADDRESS] key {fake_key}")
    )
    redactor = PiiRedactor(
        dlp_enabled=True, project_id="demo-proj", dlp_client=mock_client
    )
    text, method = await redactor.redact_async(
        f"Contact user@example.com key {fake_key}"
    )
    assert method == "cloud_dlp+regex"
    assert "[EMAIL_ADDRESS]" in text
    assert fake_key not in text
    assert "[REDACTED_SECRET]" in text

    failing_client = AsyncMock()
    failing_client.deidentify_content.side_effect = RuntimeError("DLP unavailable")
    fb_redactor = PiiRedactor(
        dlp_enabled=True, project_id="demo-proj", dlp_client=failing_client
    )
    fb_text, fb_method = await fb_redactor.redact_async("Contact user@example.com")
    assert fb_method == "regex_fallback"
    assert fb_text == "Contact [REDACTED_EMAIL]"


async def test_intent_outcome_audit_plugin_and_otel_spans(
    test_settings: Settings,
) -> None:
    buf = io.StringIO()
    configure_logging(level="INFO", project_id="demo-proj", stream=buf)
    exporter = InMemorySpanExporter()
    configure_tracing(test_settings, custom_exporter=exporter)

    try:
        audit = IntentOutcomeAuditPlugin()
        policy = AtelierPolicyGuardrailPlugin(test_settings, audit_plugin=audit)
        tracer = get_tracer("atelier_verve.test")

        with tracer.start_as_current_span("request.root") as root_span:
            set_redacted_attributes(
                root_span, {"user.note": "email me at trace@example.com"}
            )

            # 1. Successful tool call
            tool_ok = SimpleNamespace(name="inspect_garment_specifications")
            ctx_ok = SimpleNamespace(
                function_call_id="fc-ok-1",
                invocation_id="inv-1",
                agent_name="stylist_coordinator",
                state={"client_id": "client-alex"},
                session=SimpleNamespace(id="sess-1"),
            )
            await audit.before_tool_callback(
                tool=tool_ok,  # type: ignore[arg-type]
                tool_args={"product_id": "blazer-01", "note": "secret@example.com"},
                tool_context=ctx_ok,  # type: ignore[arg-type]
            )
            await audit.after_tool_callback(
                tool=tool_ok,  # type: ignore[arg-type]
                tool_args={"product_id": "blazer-01"},
                tool_context=ctx_ok,  # type: ignore[arg-type]
                result={"status": "success", "message": "Displayed blazer-01"},
            )

            # 2. Policy-blocked tool call
            tool_disc = SimpleNamespace(name="apply_vip_loyalty_discount")
            ctx_blk = SimpleNamespace(
                function_call_id="fc-blk-2",
                invocation_id="inv-2",
                agent_name="stylist_coordinator",
                state={"client_id": "client-alex"},
                session=SimpleNamespace(id="sess-1"),
            )
            await audit.before_tool_callback(
                tool=tool_disc,  # type: ignore[arg-type]
                tool_args={
                    "promo_code": "MEGA50",
                    "discount_percent": 50,
                    "reason": "x",
                },
                tool_context=ctx_blk,  # type: ignore[arg-type]
            )
            blocked = await policy.before_tool_callback(
                tool=tool_disc,  # type: ignore[arg-type]
                tool_args={
                    "promo_code": "MEGA50",
                    "discount_percent": 50,
                    "reason": "x",
                },
                tool_context=ctx_blk,  # type: ignore[arg-type]
            )
            assert blocked is not None

            # 3. Exception tool call
            tool_err = SimpleNamespace(name="get_shopping_bag_summary")
            ctx_err = SimpleNamespace(
                function_call_id="fc-err-3",
                invocation_id="inv-3",
                agent_name="stylist_coordinator",
                state={"client_id": "client-alex"},
                session=SimpleNamespace(id="sess-1"),
            )
            await audit.before_tool_callback(
                tool=tool_err,
                tool_args={},
                tool_context=ctx_err,  # type: ignore[arg-type]
            )
            await audit.on_tool_error_callback(
                tool=tool_err,  # type: ignore[arg-type]
                tool_args={},
                tool_context=ctx_err,  # type: ignore[arg-type]
                error=RuntimeError("boom"),
            )

        records = [
            json.loads(line) for line in buf.getvalue().splitlines() if line.strip()
        ]
        intents = {
            r["correlation_id"]: r
            for r in records
            if r.get("event") == "agent.tool.intent"
        }
        outcomes = {
            r["correlation_id"]: r
            for r in records
            if r.get("event") == "agent.tool.outcome"
        }
        assert set(intents) == {"fc-ok-1", "fc-blk-2", "fc-err-3"}
        assert set(outcomes) == {"fc-ok-1", "fc-blk-2", "fc-err-3"}
        assert intents["fc-ok-1"]["intended_args"]["note"] == "[REDACTED_EMAIL]"
        assert "logging.googleapis.com/trace" in intents["fc-ok-1"]
        assert outcomes["fc-ok-1"]["outcome_status"] == "success"
        assert outcomes["fc-blk-2"]["outcome_status"] == "blocked_by_policy"
        assert outcomes["fc-err-3"]["outcome_status"] == "exception"

        spans = {s.name: s for s in exporter.get_finished_spans()}
        assert "request.root" in spans
        assert "tool.execute.inspect_garment_specifications" in spans
        assert "tool.execute.apply_vip_loyalty_discount" in spans
        assert "tool.execute.get_shopping_bag_summary" in spans
        root_attrs = dict(spans["request.root"].attributes or {})
        assert root_attrs["user.note"] == "email me at [REDACTED_EMAIL]"
    finally:
        shutdown_tracing()
