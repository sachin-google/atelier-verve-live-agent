"""Catalog discovery, inventory verification, and lookbook publishing tools."""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from app.data.catalog import SYNTHETIC_CATALOG
from app.models.schemas import (
    CheckInventoryInput,
    CheckInventoryOutput,
    InspectGarmentInput,
    InspectGarmentOutput,
    PublishLookbookInput,
    PublishLookbookOutput,
    SearchCatalogInput,
    SearchCatalogOutput,
)
from app.tools.context import emit_ui_event, get_runtime, resolve_session_id
from app.tools.errors import guided_error, validation_guided_error

VALID_CATEGORIES: list[str] = [
    "all",
    "tailoring",
    "knitwear",
    "trousers",
    "footwear",
    "casual",
    "outerwear",
    "shirting",
    "evening",
    "accessories",
]
VALID_PRODUCT_IDS: list[str] = [item["id"] for item in SYNTHETIC_CATALOG]


async def search_apparel_catalog_by_style(
    query: str = "",
    category: str = "all",
    max_price_usd: int | None = None,
    season: str | None = None,
    in_stock_size: str | None = None,
    limit: int = 6,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Search the Atelier Verve catalog using semantic vector similarity and filters.

    Use this tool when a client asks to browse or discover garments by occasion,
    color, fabric, silhouette, season, budget, or required in-stock size. Matching
    items are also highlighted in the client's live showroom UI.

    Args:
        query: Free-text style, occasion, color, or fabric query (e.g.,
            "black-tie wedding jacket", "breathable coastal linen", "navy wool").
            Leave empty to list items matching only the structured filters.
        category: Optional category filter. Must be one of: "all", "tailoring",
            "knitwear", "trousers", "footwear", "casual", "outerwear",
            "shirting", "evening", or "accessories".
        max_price_usd: Optional maximum per-item price in USD (100 to 50000).
        season: Optional season filter ("spring", "summer", "autumn", "winter").
        in_stock_size: Optional size that must currently have stock > 0
            (e.g., "M", "L", "32", "42", "One Size").
        limit: Maximum number of ranked garments to return (1 to 10, default 6).
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``SearchCatalogOutput`` dict with ``status="success"``,
        ``retrieval_backend``, ``matched_count``, and ranked ``items``, or a
        ``ToolErrorResponse`` dict with ``recovery_instruction`` on invalid
        arguments or zero matches.
    """
    try:
        params = SearchCatalogInput.model_validate(
            {
                "query": query,
                "category": (category or "all").strip().lower(),
                "max_price_usd": max_price_usd,
                "season": season,
                "in_stock_size": in_stock_size,
                "limit": limit,
            }
        )
    except ValidationError as exc:
        return validation_guided_error(
            exc,
            tool_name="search_apparel_catalog_by_style",
            valid_options=VALID_CATEGORIES,
        )

    runtime = await get_runtime()
    try:
        items, backend = await runtime.store.search_garments(
            params.query,
            category=params.category,
            max_price_usd=params.max_price_usd,
            season=params.season,
            in_stock_size=params.in_stock_size,
            limit=params.limit,
        )
    except Exception as exc:
        return guided_error(
            error_code="CATALOG_SEARCH_UNAVAILABLE",
            message=f"Catalog vector query failed ({type(exc).__name__}).",
            recovery_instruction=(
                "Retry once with category='all' and a shorter query. If it fails "
                "again, apologize briefly and ask the client to try again shortly."
            ),
            retryable=True,
        )

    session_id = resolve_session_id(tool_context)
    if not items:
        return guided_error(
            error_code="NO_MATCHING_GARMENTS",
            message=(
                f"No garments matched category='{params.category}', "
                f"max_price_usd={params.max_price_usd}, season={params.season}, "
                f"in_stock_size={params.in_stock_size}."
            ),
            recovery_instruction=(
                "Broaden the search once by setting category='all', removing "
                "in_stock_size/season, or raising max_price_usd (catalog prices "
                "start at $290 USD), and explain the closest available options."
            ),
            retryable=True,
            valid_options=VALID_CATEGORIES,
        )

    emit_ui_event(
        "catalog_highlighted",
        {
            "category": params.category,
            "product_ids": [item.id for item in items],
            "retrieval_backend": backend,
        },
        session_id=session_id,
    )
    return SearchCatalogOutput(
        retrieval_backend=backend,
        matched_count=len(items),
        items=items,
        message=f"Found {len(items)} matching garment(s) via {backend}.",
    ).model_dump(mode="json")


async def inspect_garment_specifications(
    product_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Retrieve full specifications for one garment and open its UI spotlight card.

    Use this tool when the client asks about a specific garment's fabric, mill,
    fit, care instructions, exact price, pairing notes, or wants to inspect it
    closely on screen. Never guesses or falls back to a different SKU.

    Args:
        product_id: Exact Atelier Verve SKU identifier (e.g., "blazer-01",
            "knit-02", "trouser-03", "loafer-04", "shirt-05", "coat-06",
            "shirt-07", "tuxedo-08", "boot-09", "accessory-10").
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``InspectGarmentOutput`` dict containing the full garment
        record and ``in_stock_sizes``, or a ``ToolErrorResponse`` listing valid
        product IDs when the SKU does not exist.
    """
    try:
        params = InspectGarmentInput.model_validate(
            {"product_id": product_id.strip().lower()}
        )
    except ValidationError as exc:
        return validation_guided_error(
            exc,
            tool_name="inspect_garment_specifications",
            valid_options=VALID_PRODUCT_IDS,
        )

    runtime = await get_runtime()
    garment = await runtime.store.get_garment(params.product_id)
    if garment is None:
        return guided_error(
            error_code="GARMENT_NOT_FOUND",
            message=f"Product ID '{params.product_id}' does not exist in the Atelier Verve catalog.",
            recovery_instruction=(
                "Call 'search_apparel_catalog_by_style' to locate the right SKU, "
                "or retry once with one of the exact IDs in valid_options. Do not "
                "invent garment details."
            ),
            retryable=True,
            valid_options=VALID_PRODUCT_IDS,
        )

    caller_agent = getattr(tool_context, "agent_name", "") if tool_context else ""
    if caller_agent != "look_critic_agent":
        emit_ui_event(
            "product_spotlight",
            garment.model_dump(mode="json"),
            session_id=resolve_session_id(tool_context),
        )
    return InspectGarmentOutput(
        garment=garment,
        in_stock_sizes=garment.in_stock_sizes,
        message=(
            f"Displayed {garment.name} ({garment.id}, ${garment.price_usd:,} USD). "
            f"In-stock sizes: {', '.join(garment.in_stock_sizes) or 'none'}."
        ),
    ).model_dump(mode="json")


async def check_garment_size_inventory(
    product_id: str,
    size: str,
    quantity: int = 1,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Verify live stock availability for a specific garment SKU, size, and quantity.

    Use this tool before promising that a size is available or when auditing a
    curated outfit draft in the self-evaluation critic step.

    Args:
        product_id: Exact Atelier Verve SKU identifier (e.g., "tuxedo-08").
        size: Requested size label (e.g., "S", "M", "L", "XL", "32", "42",
            or "One Size").
        quantity: Number of units to verify (1 to 20, default 1).
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``CheckInventoryOutput`` dict with ``available_quantity`` and
        ``is_available``, or a ``ToolErrorResponse`` with valid sizes/SKUs if the
        product or size label is invalid.
    """
    del tool_context
    try:
        params = CheckInventoryInput.model_validate(
            {
                "product_id": product_id.strip().lower(),
                "size": size.strip(),
                "quantity": quantity,
            }
        )
    except ValidationError as exc:
        return validation_guided_error(
            exc,
            tool_name="check_garment_size_inventory",
            valid_options=VALID_PRODUCT_IDS,
        )

    runtime = await get_runtime()
    garment = await runtime.store.get_garment(params.product_id)
    if garment is None:
        return guided_error(
            error_code="GARMENT_NOT_FOUND",
            message=f"Product ID '{params.product_id}' was not found.",
            recovery_instruction="Retry once with a valid SKU from valid_options.",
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
            message=(
                f"Size '{params.size}' is not offered for {garment.name} ({garment.id})."
            ),
            recovery_instruction=(
                f"Offer the client one of the valid sizes in valid_options "
                f"(currently in stock: {', '.join(garment.in_stock_sizes)})."
            ),
            retryable=True,
            valid_options=garment.sizes,
        )

    available = garment.inventory[matched_size]
    is_available = available >= params.quantity
    msg = (
        f"{garment.name} size {matched_size} is in stock ({available} unit(s) available)."
        if is_available
        else (
            f"{garment.name} size {matched_size} has only {available} unit(s) available "
            f"(requested {params.quantity}). In-stock sizes: {', '.join(garment.in_stock_sizes)}."
        )
    )
    return CheckInventoryOutput(
        product_id=garment.id,
        product_name=garment.name,
        requested_size=matched_size,
        requested_quantity=params.quantity,
        available_quantity=available,
        is_available=is_available,
        in_stock_sizes=garment.in_stock_sizes,
        message=msg,
    ).model_dump(mode="json")


async def publish_curated_outfit_lookbook(
    look_title: str,
    occasion: str,
    product_ids: list[str],
    styling_note: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Publish a verified 2-to-5-piece outfit lookbook banner to the showroom UI.

    Call this tool after ``outfit_curation_pipeline`` returns an approved outfit
    so the client sees the coordinated garments, exact server-summed total, and
    styling commentary at the top of their showroom.

    Args:
        look_title: Concise editorial title (3-100 chars, e.g.,
            "The Autumn Evening Edit").
        occasion: Target occasion or setting (e.g., "Smart-casual dinner").
        product_ids: List of 2 to 5 distinct, valid Atelier Verve SKU IDs.
        styling_note: 2-3 sentence explanation of why the palette, fabrics, and
            silhouettes work together (10-600 chars).
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A validated ``PublishLookbookOutput`` dict with the authoritative
        ``total_price_usd``, or a ``ToolErrorResponse`` if any SKU is invalid or
        duplicated.
    """
    try:
        params = PublishLookbookInput.model_validate(
            {
                "look_title": look_title,
                "occasion": occasion,
                "product_ids": [pid.strip().lower() for pid in product_ids],
                "styling_note": styling_note,
            }
        )
    except ValidationError as exc:
        return validation_guided_error(
            exc,
            tool_name="publish_curated_outfit_lookbook",
            valid_options=VALID_PRODUCT_IDS,
        )

    deduped = list(dict.fromkeys(params.product_ids))
    if len(deduped) < 2:
        return guided_error(
            error_code="INSUFFICIENT_DISTINCT_GARMENTS",
            message="A curated lookbook requires at least 2 distinct product IDs.",
            recovery_instruction=(
                "Select 2 to 5 distinct SKUs from valid_options and retry once."
            ),
            retryable=True,
            valid_options=VALID_PRODUCT_IDS,
        )

    runtime = await get_runtime()
    garments = []
    missing = []
    for pid in deduped:
        g = await runtime.store.get_garment(pid)
        if g is None:
            missing.append(pid)
        else:
            garments.append(g)

    if missing:
        return guided_error(
            error_code="GARMENT_NOT_FOUND",
            message=f"Unknown product ID(s) in lookbook: {', '.join(missing)}.",
            recovery_instruction=(
                "Replace the unknown ID(s) with verified SKUs from valid_options "
                "and retry 'publish_curated_outfit_lookbook' once."
            ),
            retryable=True,
            valid_options=VALID_PRODUCT_IDS,
        )

    total_usd = sum(g.price_usd for g in garments)
    emit_ui_event(
        "lookbook_published",
        {
            "look_title": params.look_title,
            "occasion": params.occasion,
            "styling_note": params.styling_note,
            "total_price_usd": total_usd,
            "items": [g.model_dump(mode="json") for g in garments],
        },
        session_id=resolve_session_id(tool_context),
    )
    return PublishLookbookOutput(
        look_title=params.look_title,
        occasion=params.occasion,
        product_ids=[g.id for g in garments],
        item_names=[g.name for g in garments],
        total_price_usd=total_usd,
        styling_note=params.styling_note,
        message=(
            f"Published '{params.look_title}' ({len(garments)} pieces, "
            f"${total_usd:,} USD total) to the showroom."
        ),
    ).model_dump(mode="json")
