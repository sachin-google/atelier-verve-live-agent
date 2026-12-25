"""Read-only client concierge tools: loyalty profile, orders, and long-term memory."""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from app.config import APP_NAME
from app.data.catalog import get_seed_loyalty_profile
from app.models.schemas import (
    LoyaltyProfileOutput,
    OrderHistoryOutput,
    RecallPreferencesInput,
    RecallPreferencesOutput,
)
from app.observability.logging import get_logger
from app.observability.pii import redact_text
from app.tools.context import get_runtime, resolve_client_id
from app.tools.errors import validation_guided_error

logger = get_logger("atelier_verve.tools.concierge")


async def lookup_client_loyalty_profile(
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Look up the active client's synthetic loyalty tier, points, and promo eligibility.

    Use this tool when the client asks about their VIP status, loyalty points,
    complimentary alterations, or which discount code they qualify for.

    Args:
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``LoyaltyProfileOutput`` dict including ``loyalty_tier``,
        ``points_balance``, ``standard_promo_code``,
        ``max_eligible_discount_percent``, and ``hitl_discount_threshold_percent``.
    """
    runtime = await get_runtime()
    client_id = resolve_client_id(tool_context)
    profile = get_seed_loyalty_profile(client_id)
    threshold = runtime.settings.hitl_discount_threshold_percent
    return LoyaltyProfileOutput(
        client_id=client_id,
        display_label=profile["display_label"],
        loyalty_tier=profile["loyalty_tier"],
        points_balance=profile["points_balance"],
        standard_promo_code=profile["standard_promo_code"],
        standard_discount_percent=profile["standard_discount_percent"],
        max_eligible_discount_percent=profile["max_eligible_discount_percent"],
        hitl_discount_threshold_percent=threshold,
        complimentary_alterations=profile["complimentary_alterations"],
        message=(
            f"Client '{client_id}' is {profile['loyalty_tier']} tier "
            f"({profile['points_balance']:,} pts); standard code "
            f"{profile['standard_promo_code']} ({profile['standard_discount_percent']}%), "
            f"max eligible {profile['max_eligible_discount_percent']}%. "
            f"Discounts above {threshold}% require human approval."
        ),
    ).model_dump(mode="json")


async def lookup_client_order_history(
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Retrieve the active client's past confirmed synthetic checkout orders.

    Use this tool when the client asks about previous purchases, order IDs,
    delivery methods, or tailoring notes from earlier sessions.

    Args:
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``OrderHistoryOutput`` dict with ``order_count`` and
        newest-first ``orders``.
    """
    runtime = await get_runtime()
    client_id = resolve_client_id(tool_context)
    orders = await runtime.store.list_orders(client_id, limit=10)
    return OrderHistoryOutput(
        client_id=client_id,
        order_count=len(orders),
        orders=orders,
        message=(
            f"Found {len(orders)} past synthetic order(s) for '{client_id}'."
            if orders
            else f"No past orders found yet for '{client_id}'."
        ),
    ).model_dump(mode="json")


async def recall_client_style_preferences(
    query: str = "style sizing color fabric budget preferences",
    limit: int = 6,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Recall PII-scrubbed, cross-session style and sizing preferences for the client.

    Queries the persistent memory store (and Vertex AI Agent Engine Memory Bank
    when configured), merging with any synthetic baseline preferences for demo
    profiles (``client-alex``, ``client-maya``).

    Args:
        query: Short topic query used to rank relevant memories (e.g.,
            "jacket size and shoe size", "color palette", "budget").
        limit: Maximum number of preference statements to return (1 to 15, default 6).
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``RecallPreferencesOutput`` dict with ``memory_backend`` and
        deduplicated ``preferences``, or a ``ToolErrorResponse`` on invalid input.
    """
    try:
        params = RecallPreferencesInput.model_validate({"query": query, "limit": limit})
    except ValidationError as exc:
        return validation_guided_error(exc, tool_name="recall_client_style_preferences")

    runtime = await get_runtime()
    client_id = resolve_client_id(tool_context)

    collected: list[str] = []
    seen: set[str] = set()

    def _push(text: str) -> None:
        cleaned = redact_text(" ".join(text.strip().split()))
        if not cleaned:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            collected.append(cleaned)

    # 1. Persistent store memories (fast, already DLP/regex scrubbed).
    stored = await runtime.store.list_memories(
        client_id, query=params.query, limit=params.limit
    )
    for entry in stored:
        _push(entry.content)

    # 2. Vertex AI Agent Engine Memory Bank (when enabled).
    if runtime.memory_backend == "vertex_ai_memory_bank":
        try:
            resp = await asyncio.wait_for(
                runtime.memory_service.search_memory(
                    app_name=APP_NAME,
                    user_id=client_id,
                    query=params.query,
                ),
                timeout=5.0,
            )
            for mem in resp.memories:
                if mem.content and mem.content.parts:
                    for part in mem.content.parts:
                        if getattr(part, "text", None):
                            _push(part.text)
        except Exception as exc:
            logger.warning(
                "memory_bank.search_fallback",
                client_id=client_id,
                error_type=type(exc).__name__,
            )

    # 3. Synthetic baseline preferences for curated demo handles.
    for seed in get_seed_loyalty_profile(client_id).get("seed_preferences", []):
        _push(seed)

    trimmed = collected[: params.limit]
    return RecallPreferencesOutput(
        client_id=client_id,
        memory_backend=runtime.memory_backend,
        preferences=trimmed,
        message=(
            f"Recalled {len(trimmed)} saved preference(s) for '{client_id}'."
            if trimmed
            else f"No saved style preferences yet for '{client_id}'."
        ),
    ).model_dump(mode="json")
