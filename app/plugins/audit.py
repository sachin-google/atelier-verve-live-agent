"""ADK plugin capturing explicit agent tool *intent* (before) vs *outcome* (after).

Every tool invocation emits a paired, PII-redacted structured JSON log record
sharing a ``correlation_id``:
1. ``agent.tool.intent`` (``phase="intent"``) in ``before_tool_callback``
2. ``agent.tool.outcome`` (``phase="outcome"``) in ``after_tool_callback``,
   ``on_tool_error_callback``, or :meth:`record_blocked_outcome` (when a policy
   guardrail short-circuits execution).

Also opens and closes an OpenTelemetry span ``tool.execute.<tool_name>`` with
redacted metadata, safe for concurrent ``asyncio.Task`` execution in
``Runner.run_live()``.
"""

from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from google.adk.plugins import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app.observability.logging import get_logger
from app.observability.pii import redact_object
from app.observability.tracing import get_tracer, set_redacted_attributes
from app.tools.context import emit_ui_event, resolve_client_id, resolve_session_id

logger = get_logger("atelier_verve.audit")


@dataclass
class _InFlightIntent:
    correlation_id: str
    tool_name: str
    agent_name: str
    client_id: str
    session_id: str
    invocation_id: str
    intended_args: dict[str, Any]
    started_at: float
    span: trace.Span


def _summarize_outcome(result: Any) -> tuple[str, str | None, dict[str, Any]]:
    if isinstance(result, dict):
        err_text = str(result.get("error") or "")
        if result.get("status"):
            status = str(result["status"])
        elif "requires confirmation" in err_text.lower():
            status = "awaiting_human_approval"
        elif "error" in result:
            status = "error"
        else:
            status = "success"
        error_code = result.get("error_code")
        summary: dict[str, Any] = {"status": status}
        for key in (
            "message",
            "error",
            "error_code",
            "retryable",
            "matched_count",
            "retrieval_backend",
            "action",
            "approval_id",
            "total_price_usd",
            "look_title",
            "verdict",
            "is_available",
            "available_quantity",
            "order_count",
            "loyalty_tier",
        ):
            if key in result and result[key] is not None:
                summary[key] = result[key]
        if isinstance(result.get("bag"), dict):
            summary["bag_item_count"] = result["bag"].get("item_count")
            summary["bag_total_usd"] = result["bag"].get("total_usd")
        if isinstance(result.get("order"), dict):
            summary["order_id"] = result["order"].get("order_id")
            summary["order_total_usd"] = result["order"].get("total_usd")
        return status, (str(error_code) if error_code else None), redact_object(summary)
    return "success", None, {"value": redact_object(result, max_str_len=300)}


class IntentOutcomeAuditPlugin(BasePlugin):
    """Records paired ``agent.tool.intent`` and ``agent.tool.outcome`` events."""

    def __init__(
        self,
        *,
        name: str = "intent_outcome_audit_plugin",
        max_in_flight: int = 256,
    ) -> None:
        super().__init__(name=name)
        self._max_in_flight = max_in_flight
        self._in_flight: OrderedDict[str, _InFlightIntent] = OrderedDict()

    @staticmethod
    def _call_key(tool: BaseTool, tool_context: ToolContext) -> str:
        fc_id = getattr(tool_context, "function_call_id", None)
        if fc_id:
            return f"fc:{fc_id}"
        inv_id = getattr(tool_context, "invocation_id", None) or "inv"
        return f"inv:{inv_id}:{tool.name}"

    def _pop_intent(self, key: str) -> _InFlightIntent | None:
        return self._in_flight.pop(key, None)

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        key = self._call_key(tool, tool_context)
        correlation_id = (
            getattr(tool_context, "function_call_id", None)
            or f"act-{uuid.uuid4().hex[:12]}"
        )
        agent_name = getattr(tool_context, "agent_name", None) or "unknown_agent"
        invocation_id = getattr(tool_context, "invocation_id", None) or ""
        client_id = resolve_client_id(tool_context)
        session_id = resolve_session_id(tool_context)
        safe_args = redact_object(tool_args or {}, max_str_len=400)

        tracer = get_tracer("atelier_verve.tools")
        span = tracer.start_span(f"tool.execute.{tool.name}")
        set_redacted_attributes(
            span,
            {
                "atelier.correlation_id": correlation_id,
                "atelier.tool_name": tool.name,
                "atelier.agent_name": agent_name,
                "atelier.client_id": client_id,
                "atelier.session_id": session_id,
                "atelier.invocation_id": invocation_id,
                "atelier.phase": "intent",
            },
        )

        while len(self._in_flight) >= self._max_in_flight:
            _, stale = self._in_flight.popitem(last=False)
            stale.span.end()

        self._in_flight[key] = _InFlightIntent(
            correlation_id=str(correlation_id),
            tool_name=tool.name,
            agent_name=str(agent_name),
            client_id=client_id,
            session_id=session_id,
            invocation_id=str(invocation_id),
            intended_args=safe_args if isinstance(safe_args, dict) else {},
            started_at=time.perf_counter(),
            span=span,
        )

        logger.info(
            "agent.tool.intent",
            phase="intent",
            correlation_id=str(correlation_id),
            tool_name=tool.name,
            agent_name=str(agent_name),
            client_id=client_id,
            session_id=session_id,
            invocation_id=str(invocation_id),
            intended_args=safe_args,
        )
        emit_ui_event(
            "tool_activity",
            {
                "phase": "intent",
                "correlation_id": str(correlation_id),
                "tool_name": tool.name,
                "agent_name": str(agent_name),
                "args": safe_args,
            },
            session_id=session_id,
        )
        return None

    def record_blocked_outcome(
        self,
        *,
        tool: BaseTool,
        tool_context: ToolContext,
        block_response: dict[str, Any],
    ) -> None:
        """Closes an in-flight intent when a guardrail blocks execution before run."""
        key = self._call_key(tool, tool_context)
        record = self._pop_intent(key)
        duration_ms = (
            round((time.perf_counter() - record.started_at) * 1000, 2)
            if record
            else 0.0
        )
        correlation_id = (
            record.correlation_id if record else f"blk-{uuid.uuid4().hex[:8]}"
        )
        error_code = str(block_response.get("error_code", "POLICY_BLOCKED"))
        if record is not None:
            set_redacted_attributes(
                record.span,
                {
                    "atelier.phase": "outcome",
                    "atelier.outcome_status": "blocked_by_policy",
                    "atelier.error_code": error_code,
                    "atelier.duration_ms": duration_ms,
                },
            )
            record.span.set_status(Status(StatusCode.ERROR, error_code))
            record.span.end()

        logger.warning(
            "agent.tool.outcome",
            phase="outcome",
            correlation_id=correlation_id,
            tool_name=tool.name,
            agent_name=record.agent_name
            if record
            else getattr(tool_context, "agent_name", ""),
            client_id=record.client_id if record else resolve_client_id(tool_context),
            session_id=record.session_id
            if record
            else resolve_session_id(tool_context),
            invocation_id=record.invocation_id if record else "",
            outcome_status="blocked_by_policy",
            error_code=error_code,
            duration_ms=duration_ms,
            intended_args=record.intended_args if record else {},
            actual_outcome=redact_object(block_response, max_str_len=300),
        )

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        key = self._call_key(tool, tool_context)
        record = self._pop_intent(key)
        if record is None:
            # Already recorded (e.g., blocked by policy) or invoked outside before hook.
            return None

        duration_ms = round((time.perf_counter() - record.started_at) * 1000, 2)
        status, error_code, summary = _summarize_outcome(result)
        set_redacted_attributes(
            record.span,
            {
                "atelier.phase": "outcome",
                "atelier.outcome_status": status,
                "atelier.error_code": error_code,
                "atelier.duration_ms": duration_ms,
            },
        )
        if status == "error":
            record.span.set_status(Status(StatusCode.ERROR, error_code or "tool_error"))
        else:
            record.span.set_status(Status(StatusCode.OK))
        record.span.end()

        log_fn = logger.warning if status == "error" else logger.info
        log_fn(
            "agent.tool.outcome",
            phase="outcome",
            correlation_id=record.correlation_id,
            tool_name=tool.name,
            agent_name=record.agent_name,
            client_id=record.client_id,
            session_id=record.session_id,
            invocation_id=record.invocation_id,
            outcome_status=status,
            error_code=error_code,
            duration_ms=duration_ms,
            intended_args=record.intended_args,
            actual_outcome=summary,
        )
        emit_ui_event(
            "tool_activity",
            {
                "phase": "outcome",
                "correlation_id": record.correlation_id,
                "tool_name": tool.name,
                "agent_name": record.agent_name,
                "status": status,
                "duration_ms": duration_ms,
                "summary": summary.get("message") or summary.get("error") or status,
            },
            session_id=record.session_id,
        )
        del tool_args
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        key = self._call_key(tool, tool_context)
        record = self._pop_intent(key)
        duration_ms = (
            round((time.perf_counter() - record.started_at) * 1000, 2)
            if record
            else 0.0
        )
        correlation_id = (
            record.correlation_id if record else f"err-{uuid.uuid4().hex[:8]}"
        )
        if record is not None:
            set_redacted_attributes(
                record.span,
                {
                    "atelier.phase": "outcome",
                    "atelier.outcome_status": "exception",
                    "atelier.error_type": type(error).__name__,
                    "atelier.duration_ms": duration_ms,
                },
            )
            record.span.set_status(Status(StatusCode.ERROR, type(error).__name__))
            record.span.end()

        logger.error(
            "agent.tool.outcome",
            phase="outcome",
            correlation_id=correlation_id,
            tool_name=tool.name,
            agent_name=record.agent_name
            if record
            else getattr(tool_context, "agent_name", ""),
            client_id=record.client_id if record else resolve_client_id(tool_context),
            session_id=record.session_id
            if record
            else resolve_session_id(tool_context),
            invocation_id=record.invocation_id if record else "",
            outcome_status="exception",
            error_type=type(error).__name__,
            duration_ms=duration_ms,
            intended_args=(
                record.intended_args
                if record
                else redact_object(tool_args or {}, max_str_len=400)
            ),
            actual_outcome={"error_type": type(error).__name__},
        )
        return None
