"""Assembles the ordered ADK plugin stack for text and live ``App`` instances."""

from __future__ import annotations

from typing import Literal

from google.adk.plugins import BasePlugin, ReflectAndRetryToolPlugin

from app.config import Settings
from app.plugins.audit import IntentOutcomeAuditPlugin
from app.plugins.guardrails import (
    AtelierPolicyGuardrailPlugin,
    build_model_armor_plugin,
)


def build_plugins(
    settings: Settings,
    *,
    mode: Literal["text", "live"] = "text",
) -> list[BasePlugin]:
    """Returns the ordered guardrail, observability, and recovery plugin list.

    Order matters:
    1. ``IntentOutcomeAuditPlugin`` records ``agent.tool.intent`` first.
    2. ``AtelierPolicyGuardrailPlugin`` enforces deterministic rules and closes
       the audit span/outcome immediately on any policy block.
    3. ``ModelArmorPlugin`` (optional, when ``MODEL_ARMOR_TEMPLATE_NAME`` is set)
       screens prompts/tool outputs (and responses in text mode) via GCP.
    4. ``ReflectAndRetryToolPlugin`` guides bounded self-recovery on unexpected
       tool exceptions (``max_retries=1`` to keep live latency tight).
    """
    audit = IntentOutcomeAuditPlugin(name=f"intent_outcome_audit_{mode}")
    policy = AtelierPolicyGuardrailPlugin(
        settings,
        audit_plugin=audit,
        mode=mode,
        name=f"atelier_policy_guardrail_{mode}",
    )
    plugins: list[BasePlugin] = [audit, policy]

    model_armor = build_model_armor_plugin(settings, mode=mode)
    if model_armor is not None:
        plugins.append(model_armor)

    plugins.append(
        ReflectAndRetryToolPlugin(
            name=f"reflect_and_retry_{mode}",
            max_retries=1,
            throw_exception_if_retry_exceeded=False,
        )
    )
    return plugins
