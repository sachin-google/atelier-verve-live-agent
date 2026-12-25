"""Shopping bag, VIP discount, and synthetic checkout tools with HITL hooks.

Replaces generic CRUD tools with single-purpose, descriptively named functions.
High-stakes operations (``clear_entire_shopping_bag``, ``submit_checkout_order``,
and ``apply_vip_loyalty_discount`` above ``HITL_DISCOUNT_THRESHOLD_PERCENT``)
enforce an explicit Human-in-the-Loop stop in both text and live modes.
"""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from app.config import get_settings
from app.models.schemas import (
    AddToBagInput,
    ApplyDiscountInput,
    BagItem,
    BagMutationOutput,
    RemoveFromBagInput,
    SubmitCheckoutInput,
)
from app.observability.pii import redact_text
from app.storage.base import recompute_bag
from app.tools.approvals import (
    create_pending_approval,
    execute_apply_discount,
    execute_clear_bag,
    execute_submit_checkout,
)
from app.tools.catalog_tools import VALID_PRODUCT_IDS
from app.tools.context import (
    emit_ui_event,
    get_execution_mode,
    get_runtime,
    peek_runtime,
    resolve_client_id,
    resolve_session_id,
)
from app.tools.errors import guided_error, validation_guided_error


def needs_discount_confirmation(
    promo_code: str = "",
    discount_percent: int = 0,
    reason: str = "",
    **kwargs: Any,
) -> bool:
    """ADK ``require_confirmation`` predicate for ``apply_vip_loyalty_discount``.

    Returns ``True`` only when the discount is strictly above the HITL threshold
    (default 15%) and within the hard policy cap (default 30%). Discounts above
    the hard cap return ``False`` so they are immediately rejected by the policy
    guardrail rather than offered for human approval.
    """
    del promo_code, reason, kwargs
    runtime = peek_runtime()
    settings = runtime.settings if runtime is not None else get_settings()
    try:
        pct = int(discount_percent)
    except (TypeError, ValueError):
        return False
    return (
        settings.hitl_discount_threshold_percent < pct <= settings.max_discount_percent
    )


async def get_shopping_bag_summary(
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Read the client's current persistent shopping bag and server-computed totals.

    Use this tool whenever the client asks what is in their bag, their current
    subtotal, active promo code, or before confirming checkout details.

    Args:
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``BagMutationOutput`` dict with ``action="inspected"`` and
        the authoritative ``ShoppingBag`` state.
    """
    runtime = await get_runtime()
    client_id = resolve_client_id(tool_context)
    bag = await runtime.store.get_bag(client_id)
    return BagMutationOutput(
        action="inspected",
        bag=bag,
        message=(
            f"Shopping bag contains {bag.item_count} item(s); "
            f"subtotal ${bag.subtotal_usd:,} USD, total ${bag.total_usd:,} USD."
        ),
    ).model_dump(mode="json")


async def add_garment_to_shopping_bag(
    product_id: str,
    size: str,
    quantity: int = 1,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Add an in-stock Atelier Verve garment to the client's persistent shopping bag.

    Validates the SKU, size label, quantity cap (1-5), and available inventory,
    computes prices strictly from the authoritative catalog, persists the bag,
    and updates the live showroom drawer.

    Args:
        product_id: Exact Atelier Verve SKU ID (e.g., "blazer-01", "trouser-03").
        size: Exact size label offered for the garment (e.g., "M", "L", "32",
            "42", "One Size").
        quantity: Number of units to add (1 to 5, default 1).
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``BagMutationOutput`` dict on success, or a
        ``ToolErrorResponse`` with ``valid_options`` and ``recovery_instruction``
        if the SKU is unknown, the size is invalid, or stock is insufficient.
    """
    try:
        params = AddToBagInput.model_validate(
            {
                "product_id": product_id.strip().lower(),
                "size": size.strip(),
                "quantity": quantity,
            }
        )
    except ValidationError as exc:
        return validation_guided_error(
            exc,
            tool_name="add_garment_to_shopping_bag",
            valid_options=VALID_PRODUCT_IDS,
        )

    runtime = await get_runtime()
    garment = await runtime.store.get_garment(params.product_id)
    if garment is None:
        return guided_error(
            error_code="GARMENT_NOT_FOUND",
            message=f"Product ID '{params.product_id}' does not exist.",
            recovery_instruction=(
                "Call 'search_apparel_catalog_by_style' or retry once with a valid "
                "SKU from valid_options."
            ),
            retryable=True,
            valid_options=VALID_PRODUCT_IDS,
        )

    matched_size = next(
        (s for s in garment.inventory if s.lower() == params.size.lower()),
        None,
    )
    if matched_size is None:
        return guided_error(
            error_code="INVALID_GARMENT_SIZE",
            message=f"Size '{params.size}' is not valid for {garment.name} ({garment.id}).",
            recovery_instruction=(
                "Ask the client to choose one of the in-stock sizes in valid_options "
                "and retry 'add_garment_to_shopping_bag' with that exact size."
            ),
            retryable=True,
            valid_options=garment.in_stock_sizes or garment.sizes,
        )

    client_id = resolve_client_id(tool_context)
    session_id = resolve_session_id(tool_context)
    bag = await runtime.store.get_bag(client_id)
    items = list(bag.items)
    existing_idx = next(
        (
            i
            for i, item in enumerate(items)
            if item.product_id == garment.id and item.size == matched_size
        ),
        None,
    )
    current_qty = items[existing_idx].quantity if existing_idx is not None else 0
    new_qty = current_qty + params.quantity
    available = garment.inventory[matched_size]

    if available <= 0 or new_qty > available:
        return guided_error(
            error_code="INSUFFICIENT_INVENTORY",
            message=(
                f"{garment.name} ({garment.id}) in size {matched_size} has "
                f"{available} unit(s) in stock (requested total: {new_qty})."
            ),
            recovery_instruction=(
                "Do not add an out-of-stock size. Offer an available size from "
                "valid_options or search for a comparable garment in the requested size."
            ),
            retryable=False if available <= 0 else True,
            valid_options=garment.in_stock_sizes,
        )

    if new_qty > runtime.settings.max_item_quantity:
        return guided_error(
            error_code="QUANTITY_LIMIT_EXCEEDED",
            message=(
                f"Maximum {runtime.settings.max_item_quantity} units per SKU/size "
                f"allowed (requested total: {new_qty})."
            ),
            recovery_instruction=(
                f"Retry with a quantity keeping the total at or below "
                f"{runtime.settings.max_item_quantity}, or inform the client."
            ),
            retryable=True,
        )

    updated_line = BagItem(
        product_id=garment.id,
        name=garment.name,
        color=garment.color,
        image=garment.image,
        size=matched_size,
        unit_price_usd=garment.price_usd,
        quantity=new_qty,
        line_total_usd=garment.price_usd * new_qty,
    )
    if existing_idx is not None:
        items[existing_idx] = updated_line
    else:
        items.append(updated_line)

    updated_bag = recompute_bag(
        client_id,
        items,
        discount_code=bag.discount_code,
        discount_percent=bag.discount_percent,
    )
    await runtime.store.save_bag(updated_bag)
    emit_ui_event(
        "bag_updated", updated_bag.model_dump(mode="json"), session_id=session_id
    )
    return BagMutationOutput(
        action="added",
        bag=updated_bag,
        message=(
            f"Added {params.quantity}x {garment.name} (size {matched_size}, "
            f"${garment.price_usd:,} USD each). Bag total: ${updated_bag.total_usd:,} USD."
        ),
    ).model_dump(mode="json")


async def remove_garment_from_shopping_bag(
    product_id: str,
    size: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Remove a single garment SKU (optionally one size) from the shopping bag.

    To empty the entire bag at once, use ``clear_entire_shopping_bag`` instead
    (which requires explicit human confirmation).

    Args:
        product_id: Exact SKU ID currently in the client's bag (e.g., "knit-02").
        size: Optional size to remove. If omitted, removes all sizes of that SKU.
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``BagMutationOutput`` dict on success, or a
        ``ToolErrorResponse`` listing SKUs currently in the bag if not found.
    """
    try:
        params = RemoveFromBagInput.model_validate(
            {"product_id": product_id.strip().lower(), "size": size}
        )
    except ValidationError as exc:
        return validation_guided_error(
            exc, tool_name="remove_garment_from_shopping_bag"
        )

    runtime = await get_runtime()
    client_id = resolve_client_id(tool_context)
    session_id = resolve_session_id(tool_context)
    bag = await runtime.store.get_bag(client_id)

    remaining = [
        item
        for item in bag.items
        if not (
            item.product_id == params.product_id
            and (params.size is None or item.size.lower() == params.size.lower())
        )
    ]
    if len(remaining) == len(bag.items):
        in_bag = [f"{i.product_id} ({i.size})" for i in bag.items]
        return guided_error(
            error_code="ITEM_NOT_IN_BAG",
            message=(
                f"'{params.product_id}'"
                + (f" (size {params.size})" if params.size else "")
                + " is not currently in the shopping bag."
            ),
            recovery_instruction=(
                "Check valid_options for items currently in the bag (or call "
                "'get_shopping_bag_summary') and confirm with the client."
            ),
            retryable=False,
            valid_options=in_bag,
        )

    updated_bag = recompute_bag(
        client_id,
        remaining,
        discount_code=bag.discount_code,
        discount_percent=bag.discount_percent,
    )
    await runtime.store.save_bag(updated_bag)
    emit_ui_event(
        "bag_updated", updated_bag.model_dump(mode="json"), session_id=session_id
    )
    return BagMutationOutput(
        action="removed",
        bag=updated_bag,
        message=(
            f"Removed '{params.product_id}' from the bag. "
            f"Remaining: {updated_bag.item_count} item(s), total ${updated_bag.total_usd:,} USD."
        ),
    ).model_dump(mode="json")


async def clear_entire_shopping_bag(
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Clear every item and active discount from the client's shopping bag (HITL).

    High-stakes destructive action requiring explicit human confirmation:
    - In text/REST and ``adk web`` mode, gated by ADK ``require_confirmation=True``.
    - In Live Avatar mode, persists a pending approval and returns
      ``status="awaiting_human_approval"`` without clearing the bag until the
      client clicks Approve in the UI.

    Args:
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A ``BagMutationOutput`` dict once confirmed, a ``PendingApprovalResponse``
        dict while awaiting live human approval, or a ``ToolErrorResponse`` if
        the bag is already empty.
    """
    runtime = await get_runtime()
    client_id = resolve_client_id(tool_context)
    session_id = resolve_session_id(tool_context)
    bag = await runtime.store.get_bag(client_id)

    if not bag.items:
        return guided_error(
            error_code="EMPTY_SHOPPING_BAG",
            message="The shopping bag is already empty; nothing to clear.",
            recovery_instruction="Inform the client their bag is already empty. Do not retry.",
            retryable=False,
        )

    if get_execution_mode() == "live":
        return await create_pending_approval(
            runtime.store,
            client_id=client_id,
            session_id=session_id,
            action_type="clear_entire_shopping_bag",
            payload={"item_count": bag.item_count, "total_usd": bag.total_usd},
            summary=(
                f"Clear all {bag.item_count} item(s) (${bag.total_usd:,} USD) "
                "and any active promo code from your shopping bag."
            ),
        )

    return await execute_clear_bag(
        runtime.store, client_id=client_id, session_id=session_id
    )


async def apply_vip_loyalty_discount(
    promo_code: str,
    discount_percent: int,
    reason: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Apply a VIP loyalty promo code to the client's shopping bag (HITL > 15%).

    House policy:
    - 1%-15%: applied immediately.
    - 16%-30%: requires explicit Human-in-the-Loop confirmation (ADK
      ``ToolConfirmation`` in text mode; persisted UI approval modal in live mode).
    - Above 30%: strictly rejected with ``POLICY_DISCOUNT_CAP_EXCEEDED``.

    Args:
        promo_code: Alphanumeric promo code (3-32 chars, e.g., "VERVE-WELCOME10",
            "VERVE-GOLD15", "VERVE-VIP20").
        discount_percent: Integer percentage discount (1 to 30 permitted by policy).
        reason: Brief justification for the discount (e.g., "Gold VIP privilege",
            "Full curated look bundle").
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A ``BagMutationOutput`` dict on success, a ``PendingApprovalResponse``
        dict when awaiting live approval for >15%, or a ``ToolErrorResponse`` on
        policy violation, invalid input, or empty bag.
    """
    try:
        params = ApplyDiscountInput.model_validate(
            {
                "promo_code": promo_code,
                "discount_percent": discount_percent,
                "reason": reason,
            }
        )
    except ValidationError as exc:
        return validation_guided_error(exc, tool_name="apply_vip_loyalty_discount")

    runtime = await get_runtime()
    settings = runtime.settings
    if params.discount_percent > settings.max_discount_percent:
        return guided_error(
            error_code="POLICY_DISCOUNT_CAP_EXCEEDED",
            message=(
                f"Discount of {params.discount_percent}% exceeds the strict "
                f"{settings.max_discount_percent}% Atelier Verve policy ceiling."
            ),
            recovery_instruction=(
                f"Do not retry above {settings.max_discount_percent}%. Politely decline "
                f"and offer to check the client's eligible loyalty tier (up to "
                f"{settings.max_discount_percent}% max)."
            ),
            retryable=False,
        )

    client_id = resolve_client_id(tool_context)
    session_id = resolve_session_id(tool_context)
    bag = await runtime.store.get_bag(client_id)
    if not bag.items:
        return guided_error(
            error_code="EMPTY_SHOPPING_BAG",
            message="Cannot apply a loyalty discount to an empty shopping bag.",
            recovery_instruction=(
                "Add at least one garment with 'add_garment_to_shopping_bag' before "
                "applying a promo code."
            ),
            retryable=True,
        )

    if (
        get_execution_mode() == "live"
        and params.discount_percent > settings.hitl_discount_threshold_percent
    ):
        savings = round(bag.subtotal_usd * params.discount_percent / 100)
        return await create_pending_approval(
            runtime.store,
            client_id=client_id,
            session_id=session_id,
            action_type="apply_vip_loyalty_discount",
            payload={
                "promo_code": params.promo_code.upper(),
                "discount_percent": params.discount_percent,
                "reason": redact_text(params.reason),
            },
            summary=(
                f"Apply high-value VIP discount {params.promo_code.upper()} "
                f"({params.discount_percent}% off, saving ${savings:,} USD on "
                f"${bag.subtotal_usd:,} USD subtotal)."
            ),
        )

    return await execute_apply_discount(
        runtime.store,
        settings,
        client_id=client_id,
        session_id=session_id,
        promo_code=params.promo_code,
        discount_percent=params.discount_percent,
        reason=params.reason,
    )


async def submit_checkout_order(
    delivery_method: str = "standard_courier",
    tailoring_note: str = "",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Submit a synthetic checkout order for the client's current bag (HITL).

    High-stakes action requiring explicit human confirmation before an order is
    created or the bag is cleared. No real payment is ever processed, and any
    PII inside ``tailoring_note`` is scrubbed prior to storage.

    Args:
        delivery_method: One of "standard_courier", "express_courier", or
            "atelier_pickup" (default "standard_courier").
        tailoring_note: Optional non-PII alteration note (max 300 chars, e.g.,
            "Hem trousers to 31-inch inseam with no break").
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A ``CheckoutOrderOutput`` dict once confirmed, a ``PendingApprovalResponse``
        dict while awaiting live human approval, or a ``ToolErrorResponse`` if
        the bag is empty or inventory is insufficient.
    """
    try:
        params = SubmitCheckoutInput.model_validate(
            {
                "delivery_method": (delivery_method or "standard_courier")
                .strip()
                .lower(),
                "tailoring_note": tailoring_note,
            }
        )
    except ValidationError as exc:
        return validation_guided_error(
            exc,
            tool_name="submit_checkout_order",
            valid_options=["standard_courier", "express_courier", "atelier_pickup"],
        )

    runtime = await get_runtime()
    client_id = resolve_client_id(tool_context)
    session_id = resolve_session_id(tool_context)
    bag = await runtime.store.get_bag(client_id)

    if not bag.items:
        return guided_error(
            error_code="EMPTY_SHOPPING_BAG",
            message="Cannot place a checkout order because the shopping bag is empty.",
            recovery_instruction=(
                "Do not retry checkout. Ask the client which garment(s) and size(s) "
                "to add via 'add_garment_to_shopping_bag' first."
            ),
            retryable=False,
        )

    clean_note = redact_text(params.tailoring_note)
    if get_execution_mode() == "live":
        return await create_pending_approval(
            runtime.store,
            client_id=client_id,
            session_id=session_id,
            action_type="submit_checkout_order",
            payload={
                "delivery_method": params.delivery_method,
                "tailoring_note": clean_note,
                "item_count": bag.item_count,
                "total_usd": bag.total_usd,
            },
            summary=(
                f"Place synthetic order for {bag.item_count} item(s) totaling "
                f"${bag.total_usd:,} USD via "
                f"{params.delivery_method.replace('_', ' ')} "
                "(no real payment charged)."
            ),
        )

    return await execute_submit_checkout(
        runtime.store,
        client_id=client_id,
        session_id=session_id,
        delivery_method=params.delivery_method,
        tailoring_note=clean_note,
    )
