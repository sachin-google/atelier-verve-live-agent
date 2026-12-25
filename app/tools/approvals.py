"""Shared execution engine for Human-in-the-Loop (HITL) gated mutations.

Used by:
- Native ADK ``FunctionTool(..., require_confirmation=...)`` once confirmed in
  ``run_async()`` (text/REST and ``adk web``).
- ``POST /api/approvals/{approval_id}/decide`` after a human explicitly clicks
  Approve or Reject during a ``run_live()`` Live Avatar session (where ADK
  2.17.1 does not yet intercept mid-session ``adk_request_confirmation``).
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from app.config import Settings
from app.models.schemas import (
    ApprovalActionType,
    BagMutationOutput,
    CheckoutOrderOutput,
    OrderRecord,
    PendingApprovalRecord,
    PendingApprovalResponse,
)
from app.observability.logging import get_logger
from app.observability.pii import redact_text
from app.observability.tracing import get_tracer, set_redacted_attributes
from app.storage.base import AtelierStore, recompute_bag, utc_now_iso
from app.tools.context import emit_ui_event
from app.tools.errors import guided_error

logger = get_logger("atelier_verve.approvals")


async def execute_clear_bag(
    store: AtelierStore,
    *,
    client_id: str,
    session_id: str,
) -> dict[str, Any]:
    """Clears all items and active discounts from ``client_id``'s shopping bag."""
    current = await store.get_bag(client_id)
    removed_count = current.item_count
    cleared = await store.save_bag(recompute_bag(client_id, []))
    emit_ui_event("bag_updated", cleared.model_dump(mode="json"), session_id=session_id)
    return BagMutationOutput(
        action="cleared",
        bag=cleared,
        message=f"Cleared {removed_count} item(s) from the shopping bag.",
    ).model_dump(mode="json")


async def execute_apply_discount(
    store: AtelierStore,
    settings: Settings,
    *,
    client_id: str,
    session_id: str,
    promo_code: str,
    discount_percent: int,
    reason: str,
) -> dict[str, Any]:
    """Applies a validated loyalty discount (strictly capped at ``max_discount_percent``)."""
    if discount_percent > settings.max_discount_percent:
        return guided_error(
            error_code="POLICY_DISCOUNT_CAP_EXCEEDED",
            message=(
                f"Requested discount of {discount_percent}% exceeds the strict "
                f"Atelier Verve policy maximum of {settings.max_discount_percent}%."
            ),
            recovery_instruction=(
                f"Do not retry above {settings.max_discount_percent}%. Politely inform "
                f"the client that the maximum permitted privilege is "
                f"{settings.max_discount_percent}% (and discounts above "
                f"{settings.hitl_discount_threshold_percent}% require approval)."
            ),
            retryable=False,
        )

    bag = await store.get_bag(client_id)
    if not bag.items:
        return guided_error(
            error_code="EMPTY_SHOPPING_BAG",
            message="Cannot apply a loyalty discount to an empty shopping bag.",
            recovery_instruction=(
                "Add at least one garment using 'add_garment_to_shopping_bag' first, "
                "then reapply the discount."
            ),
            retryable=True,
        )

    normalized_code = promo_code.strip().upper()
    updated = recompute_bag(
        client_id,
        bag.items,
        discount_code=normalized_code,
        discount_percent=discount_percent,
    )
    await store.save_bag(updated)
    emit_ui_event("bag_updated", updated.model_dump(mode="json"), session_id=session_id)
    return BagMutationOutput(
        action="discount_applied",
        bag=updated,
        message=(
            f"Applied {normalized_code} ({discount_percent}% off, saving "
            f"${updated.discount_amount_usd:,} USD) — reason: {redact_text(reason)}. "
            f"New total is ${updated.total_usd:,} USD."
        ),
    ).model_dump(mode="json")


async def execute_submit_checkout(
    store: AtelierStore,
    *,
    client_id: str,
    session_id: str,
    delivery_method: Literal["standard_courier", "express_courier", "atelier_pickup"],
    tailoring_note: str = "",
) -> dict[str, Any]:
    """Creates a confirmed synthetic order from the current bag and clears the bag."""
    bag = await store.get_bag(client_id)
    if not bag.items:
        return guided_error(
            error_code="EMPTY_SHOPPING_BAG",
            message="Cannot submit a checkout order because the shopping bag is empty.",
            recovery_instruction=(
                "Do not retry checkout. Ask the client which garment(s) and size(s) "
                "they would like to add via 'add_garment_to_shopping_bag'."
            ),
            retryable=False,
        )

    # Re-verify inventory against authoritative catalog before creating the order.
    for item in bag.items:
        garment = await store.get_garment(item.product_id)
        if garment is None:
            return guided_error(
                error_code="GARMENT_NOT_FOUND",
                message=f"Bag item '{item.product_id}' is no longer in the catalog.",
                recovery_instruction=(
                    f"Remove '{item.product_id}' with 'remove_garment_from_shopping_bag' "
                    "and ask the client before resubmitting checkout."
                ),
                retryable=False,
            )
        available = garment.inventory.get(item.size, 0)
        if available < item.quantity:
            return guided_error(
                error_code="INSUFFICIENT_INVENTORY",
                message=(
                    f"'{garment.name}' size {item.size} has only {available} unit(s) "
                    f"available (bag requests {item.quantity})."
                ),
                recovery_instruction=(
                    "Adjust the bag item to an in-stock size or lower quantity, then "
                    "request checkout confirmation again."
                ),
                retryable=False,
                valid_options=garment.in_stock_sizes,
            )

    order = OrderRecord(
        order_id=f"AV-{uuid.uuid4().hex[:8].upper()}",
        client_id=client_id,
        items=list(bag.items),
        subtotal_usd=bag.subtotal_usd,
        discount_code=bag.discount_code,
        discount_percent=bag.discount_percent,
        discount_amount_usd=bag.discount_amount_usd,
        total_usd=bag.total_usd,
        delivery_method=delivery_method,
        tailoring_note=redact_text(tailoring_note).strip()[:300],
        created_at=utc_now_iso(),
    )
    await store.create_order(order)
    empty_bag = await store.save_bag(recompute_bag(client_id, []))
    emit_ui_event(
        "order_confirmed", order.model_dump(mode="json"), session_id=session_id
    )
    emit_ui_event(
        "bag_updated", empty_bag.model_dump(mode="json"), session_id=session_id
    )
    return CheckoutOrderOutput(
        order=order,
        message=(
            f"Synthetic order {order.order_id} confirmed for ${order.total_usd:,} USD "
            f"({delivery_method.replace('_', ' ')}). No real payment was charged."
        ),
    ).model_dump(mode="json")


async def create_pending_approval(
    store: AtelierStore,
    *,
    client_id: str,
    session_id: str,
    action_type: ApprovalActionType,
    payload: dict[str, Any],
    summary: str,
) -> dict[str, Any]:
    """Persists a pending HITL approval without mutating state and notifies the UI."""
    record = PendingApprovalRecord(
        approval_id=f"apr-{uuid.uuid4().hex[:12]}",
        client_id=client_id,
        session_id=session_id,
        action_type=action_type,
        payload=payload,
        summary=redact_text(summary),
        status="pending",
        created_at=utc_now_iso(),
    )
    await store.create_approval(record)
    logger.info(
        "hitl.approval_requested",
        approval_id=record.approval_id,
        client_id=client_id,
        session_id=session_id,
        action_type=action_type,
        summary=record.summary,
    )
    emit_ui_event(
        "approval_required", record.model_dump(mode="json"), session_id=session_id
    )
    return PendingApprovalResponse(
        approval_id=record.approval_id,
        action_type=action_type,
        summary=record.summary,
        message=(
            f"PAUSED FOR HUMAN APPROVAL (id={record.approval_id}): {record.summary}. "
            "No changes have been applied yet. Do NOT call this tool again; ask the "
            "client to click Approve or Reject in the confirmation dialog on screen."
        ),
    ).model_dump(mode="json")


async def decide_pending_approval(
    store: AtelierStore,
    settings: Settings,
    *,
    approval_id: str,
    client_id: str,
    approved: bool,
    decision_note: str = "",
) -> PendingApprovalRecord:
    """Applies a human Approve/Reject decision to a persisted pending approval."""
    tracer = get_tracer("atelier_verve.approvals")
    with tracer.start_as_current_span("hitl.decide_approval") as span:
        set_redacted_attributes(
            span,
            {
                "hitl.approval_id": approval_id,
                "hitl.client_id": client_id,
                "hitl.approved": approved,
            },
        )
        record = await store.get_approval(approval_id)
        if record is None:
            raise KeyError(f"Approval '{approval_id}' not found.")
        if record.client_id != client_id:
            raise PermissionError("Approval belongs to a different client profile.")
        if record.status != "pending":
            raise ValueError(f"Approval '{approval_id}' was already {record.status}.")

        clean_note = redact_text(decision_note).strip()[:240]
        if not approved:
            updated = record.model_copy(
                update={
                    "status": "rejected",
                    "decided_at": utc_now_iso(),
                    "decision_note": clean_note or "Rejected by client.",
                    "result": {
                        "status": "rejected",
                        "message": f"Client rejected '{record.action_type}'. No changes were made.",
                    },
                }
            )
            await store.update_approval(updated)
            logger.info(
                "hitl.approval_decided",
                approval_id=approval_id,
                client_id=client_id,
                action_type=record.action_type,
                decision="rejected",
            )
            emit_ui_event(
                "approval_resolved",
                updated.model_dump(mode="json"),
                session_id=record.session_id,
            )
            return updated

        if record.action_type == "clear_entire_shopping_bag":
            result = await execute_clear_bag(
                store, client_id=record.client_id, session_id=record.session_id
            )
        elif record.action_type == "apply_vip_loyalty_discount":
            result = await execute_apply_discount(
                store,
                settings,
                client_id=record.client_id,
                session_id=record.session_id,
                promo_code=str(record.payload["promo_code"]),
                discount_percent=int(record.payload["discount_percent"]),
                reason=str(record.payload.get("reason", "Approved VIP privilege")),
            )
        elif record.action_type == "submit_checkout_order":
            result = await execute_submit_checkout(
                store,
                client_id=record.client_id,
                session_id=record.session_id,
                delivery_method=record.payload.get(
                    "delivery_method", "standard_courier"
                ),
                tailoring_note=str(record.payload.get("tailoring_note", "")),
            )
        else:
            raise ValueError(f"Unsupported approval action '{record.action_type}'.")

        updated = record.model_copy(
            update={
                "status": "approved",
                "decided_at": utc_now_iso(),
                "decision_note": clean_note or "Approved by client.",
                "result": result,
            }
        )
        await store.update_approval(updated)
        logger.info(
            "hitl.approval_decided",
            approval_id=approval_id,
            client_id=client_id,
            action_type=record.action_type,
            decision="approved",
            outcome_status=result.get("status"),
        )
        emit_ui_event(
            "approval_resolved",
            updated.model_dump(mode="json"),
            session_id=record.session_id,
        )
        return updated
