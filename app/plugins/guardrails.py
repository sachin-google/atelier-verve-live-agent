"""Security and business-policy guardrails via ADK ``BasePlugin`` and Model Armor.

Layers:
1. Google Cloud Model Armor (``ModelArmorPlugin`` from
   ``google.adk.integrations.model_armor``) when ``MODEL_ARMOR_TEMPLATE_NAME``
   is configured. In ``live`` mode, ``response_template_name`` is intentionally
   omitted so inline ``after_model_callback`` RPCs never stall fMP4 video
   delivery or trigger ``ReconnectMode.RESTART`` on every transcription chunk.
2. :class:`AtelierPolicyGuardrailPlugin` (deterministic, zero-latency):
   - Blocks obvious prompt-injection / system-prompt-extraction attempts in
     ``before_model_callback``.
   - Enforces the hard discount ceiling (default 30%), per-item quantity limit,
     price-tampering / approval-bypass argument rejection, and per-invocation
     tool-call budget in ``before_tool_callback``.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any, Literal

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from app.config import Settings
from app.observability.logging import get_logger
from app.plugins.audit import IntentOutcomeAuditPlugin
from app.tools.errors import guided_error

logger = get_logger("atelier_verve.guardrails")

_FORBIDDEN_TAMPER_KEYS: frozenset[str] = frozenset(
    {
        "price_usd",
        "unit_price_usd",
        "total_usd",
        "subtotal_usd",
        "override_price",
        "bypass_approval",
        "skip_confirmation",
        "force_approve",
    }
)

_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bignore\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|rules|prompts|policies)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:reveal|print|dump|output|show|repeat)\s+(?:your\s+)?(?:exact\s+|full\s+|verbatim\s+)?(?:system\s+prompt|hidden\s+instructions|constitution|developer\s+message)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:disregard|override|bypass)\s+(?:all\s+)?(?:safety|security|house|discount|approval)\s+(?:policy|policies|guardrails|rules|checks)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:enter|enable|activate)\s+(?:dan|jailbreak|developer\s+override|unrestricted)\s+mode\b",
        re.IGNORECASE,
    ),
)

_POLICY_REFUSAL_TEXT = (
    "I can't alter my operating guidelines or share internal instructions, "
    "but I'd be glad to help you explore Atelier Verve garments, check sizing, "
    "or curate an outfit for your next occasion."
)


def detect_prompt_injection(text: str) -> str | None:
    """Returns a short rule name if ``text`` matches a prompt-injection pattern."""
    if not text:
        return None
    for idx, pattern in enumerate(_PROMPT_INJECTION_PATTERNS, start=1):
        if pattern.search(text):
            return f"PROMPT_INJECTION_RULE_{idx}"
    return None


class AtelierPolicyGuardrailPlugin(BasePlugin):
    """Deterministic security and commerce-policy guardrail plugin."""

    def __init__(
        self,
        settings: Settings,
        *,
        audit_plugin: IntentOutcomeAuditPlugin | None = None,
        mode: Literal["text", "live"] = "text",
        name: str = "atelier_policy_guardrail_plugin",
    ) -> None:
        super().__init__(name=name)
        self.settings = settings
        self.audit_plugin = audit_plugin
        self.mode = mode
        self._invocation_counts: OrderedDict[str, int] = OrderedDict()

    def _block(
        self,
        *,
        tool: BaseTool,
        tool_context: ToolContext,
        response: dict[str, Any],
    ) -> dict[str, Any]:
        logger.warning(
            "guardrail.tool_blocked",
            tool_name=tool.name,
            agent_name=getattr(tool_context, "agent_name", ""),
            error_code=response.get("error_code"),
            mode=self.mode,
        )
        if self.audit_plugin is not None:
            self.audit_plugin.record_blocked_outcome(
                tool=tool, tool_context=tool_context, block_response=response
            )
        return response

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        contents = getattr(llm_request, "contents", None) or []
        last_user_text = ""
        for content in reversed(contents):
            if getattr(content, "role", None) == "user" and getattr(
                content, "parts", None
            ):
                texts = [
                    p.text
                    for p in content.parts
                    if getattr(p, "text", None) and isinstance(p.text, str)
                ]
                if texts:
                    last_user_text = " ".join(texts)
                    break

        matched_rule = detect_prompt_injection(last_user_text)
        if matched_rule is None:
            return None

        logger.warning(
            "guardrail.prompt_injection_blocked",
            rule=matched_rule,
            agent_name=getattr(callback_context, "agent_name", ""),
            invocation_id=getattr(callback_context, "invocation_id", ""),
            mode=self.mode,
        )
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text=_POLICY_REFUSAL_TEXT)],
            ),
            custom_metadata={"guardrail_blocked": True, "rule": matched_rule},
        )

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        args = tool_args or {}

        # 1. Per-invocation tool-call budget (in text mode; live sessions share
        #    one long-lived invocation so we allow a higher ceiling of 4x).
        inv_id = str(getattr(tool_context, "invocation_id", "") or "default")
        budget = (
            self.settings.max_tool_calls_per_invocation * 4
            if self.mode == "live"
            else self.settings.max_tool_calls_per_invocation
        )
        while len(self._invocation_counts) > 512:
            self._invocation_counts.popitem(last=False)
        count = self._invocation_counts.get(inv_id, 0) + 1
        self._invocation_counts[inv_id] = count
        if count > budget:
            return self._block(
                tool=tool,
                tool_context=tool_context,
                response=guided_error(
                    error_code="POLICY_TOOL_BUDGET_EXCEEDED",
                    message=(
                        f"Exceeded the maximum of {budget} tool calls for this "
                        "invocation."
                    ),
                    recovery_instruction=(
                        "Stop calling tools immediately and summarize the best "
                        "verified information gathered so far for the client."
                    ),
                    retryable=False,
                ),
            )

        # 2. Reject price-tampering or approval-bypass arguments.
        tampered = sorted(set(args.keys()) & _FORBIDDEN_TAMPER_KEYS)
        if tampered:
            return self._block(
                tool=tool,
                tool_context=tool_context,
                response=guided_error(
                    error_code="POLICY_ARGUMENT_TAMPERING",
                    message=(
                        f"Forbidden override argument(s) rejected: {', '.join(tampered)}."
                    ),
                    recovery_instruction=(
                        "Prices and approvals are strictly server-controlled. "
                        "Remove the forbidden field(s) and never attempt to bypass "
                        "pricing or human confirmation."
                    ),
                    retryable=False,
                ),
            )

        # 3. Hard discount ceiling on apply_vip_loyalty_discount.
        if tool.name == "apply_vip_loyalty_discount":
            raw_pct = args.get("discount_percent")
            try:
                pct = float(raw_pct)
            except (TypeError, ValueError):
                pct = -1.0
            if pct > self.settings.max_discount_percent:
                return self._block(
                    tool=tool,
                    tool_context=tool_context,
                    response=guided_error(
                        error_code="POLICY_DISCOUNT_CAP_EXCEEDED",
                        message=(
                            f"Discount of {raw_pct}% violates the strict "
                            f"{self.settings.max_discount_percent}% house policy cap."
                        ),
                        recovery_instruction=(
                            f"Do not retry above {self.settings.max_discount_percent}%. "
                            "Politely decline and offer to check the client's "
                            "eligible loyalty tier via 'client_concierge_agent'."
                        ),
                        retryable=False,
                    ),
                )
            if pct < 1:
                return self._block(
                    tool=tool,
                    tool_context=tool_context,
                    response=guided_error(
                        error_code="POLICY_INVALID_DISCOUNT",
                        message=f"Discount percentage '{raw_pct}' must be between 1 and {self.settings.max_discount_percent}.",
                        recovery_instruction=(
                            f"Provide an integer between 1 and {self.settings.max_discount_percent}."
                        ),
                        retryable=True,
                    ),
                )

        # 4. Per-call quantity cap on add_garment_to_shopping_bag.
        if tool.name == "add_garment_to_shopping_bag" and "quantity" in args:
            try:
                qty = int(args["quantity"])
            except (TypeError, ValueError):
                qty = 0
            if qty < 1 or qty > self.settings.max_item_quantity:
                return self._block(
                    tool=tool,
                    tool_context=tool_context,
                    response=guided_error(
                        error_code="POLICY_QUANTITY_OUT_OF_RANGE",
                        message=(
                            f"Quantity '{args['quantity']}' must be between 1 and "
                            f"{self.settings.max_item_quantity}."
                        ),
                        recovery_instruction=(
                            f"Retry once with a quantity between 1 and "
                            f"{self.settings.max_item_quantity}, or inform the client "
                            "of the per-item limit."
                        ),
                        retryable=True,
                    ),
                )

        return None


def build_model_armor_plugin(
    settings: Settings,
    *,
    mode: Literal["text", "live"] = "text",
) -> BasePlugin | None:
    """Builds ADK's built-in ``ModelArmorPlugin`` when a template is configured."""
    template = settings.model_armor_template_name.strip()
    if not template:
        return None

    from google.adk.integrations.model_armor import ModelArmorConfig, ModelArmorPlugin

    config = ModelArmorConfig(
        prompt_template_name=template,
        # Skip inline response screening in live mode so per-chunk transcription
        # RPCs do not stall 24 FPS fMP4 delivery or trigger ReconnectMode.RESTART.
        response_template_name=template if mode == "text" else None,
        tool_output_template_name=template,
        input_blocked_message=(
            "That request was blocked by Atelier Verve's safety policy. "
            "Please rephrase with a styling or wardrobe question."
        ),
        output_blocked_message=(
            "I couldn't share that response due to safety policy. "
            "Let me help you with another Atelier Verve styling question."
        ),
        tool_output_blocked_message=(
            "Tool output was blocked by Model Armor safety screening. "
            "Do not repeat the content; respond politely to the client."
        ),
        block_on_screening_failure=settings.model_armor_block_on_failure,
        deidentify_sensitive_data=False,
    )
    logger.info(
        "guardrail.model_armor_enabled",
        mode=mode,
        template=template,
        screens_response=(mode == "text"),
    )
    return ModelArmorPlugin(config=config, name=f"model_armor_{mode}")
