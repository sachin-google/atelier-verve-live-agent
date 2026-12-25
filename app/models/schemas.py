"""Strict Pydantic v2 input/output schemas for tools, agents, and API payloads.

Every schema sets ``extra="forbid"`` to reject unexpected fields, constrain LLM
inputs and outputs, and produce deterministic JSON Schema definitions via
:func:`export_all_json_schemas`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

GarmentCategory = Literal[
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
CatalogCategoryFilter = Literal[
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
ApprovalActionType = Literal[
    "submit_checkout_order",
    "clear_entire_shopping_bag",
    "apply_vip_loyalty_discount",
]
ApprovalStatus = Literal["pending", "approved", "rejected", "expired"]


class StrictSchema(BaseModel):
    """Base model enforcing strict JSON Schema validation with no extra fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------------------
# Guided Error & HITL Response Schemas
# ---------------------------------------------------------------------------


class ToolErrorResponse(StrictSchema):
    """Structured, LLM-actionable error returned instead of raising or guessing."""

    status: Literal["error"] = "error"
    error_code: str = Field(
        description="Machine-readable error code (e.g., GARMENT_NOT_FOUND)."
    )
    retryable: bool = Field(
        description="Whether the agent may retry after adjusting arguments."
    )
    message: str = Field(description="Concise explanation of what failed.")
    recovery_instruction: str = Field(
        description="Explicit next step telling the LLM how to recover or respond."
    )
    valid_options: list[str] = Field(
        default_factory=list,
        description="Optional list of valid IDs, sizes, or categories to choose from.",
    )


class PendingApprovalResponse(StrictSchema):
    """Returned when a high-stakes action pauses for explicit human confirmation."""

    status: Literal["awaiting_human_approval"] = "awaiting_human_approval"
    approval_id: str = Field(description="Unique ID of the persisted pending approval.")
    action_type: ApprovalActionType
    summary: str = Field(
        description="Human-readable summary shown in the approval modal."
    )
    retryable: bool = Field(default=False)
    message: str = Field(
        description="Instruction telling the agent NOT to retry and to ask the user to confirm."
    )


class PendingApprovalRecord(StrictSchema):
    """Persisted HITL approval record stored in Firestore or SQLite."""

    approval_id: str
    client_id: str
    session_id: str
    action_type: ApprovalActionType
    payload: dict[str, Any]
    summary: str
    status: ApprovalStatus = "pending"
    created_at: str
    decided_at: str | None = None
    decision_note: str | None = None
    result: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Domain Models
# ---------------------------------------------------------------------------


class Garment(StrictSchema):
    """Complete synthetic Atelier Verve garment record."""

    id: str = Field(pattern=r"^[a-z]+-\d{2}$")
    name: str = Field(min_length=2, max_length=140)
    category: GarmentCategory
    color: str
    price_usd: int = Field(gt=0, le=50000)
    fabric: str
    fit: str
    seasons: list[str]
    occasions: list[str]
    inventory: dict[str, int]
    availability_note: str
    image: str
    care: str
    styling_note: str
    pairs_with: list[str] = Field(default_factory=list)

    @property
    def sizes(self) -> list[str]:
        return list(self.inventory.keys())

    @property
    def in_stock_sizes(self) -> list[str]:
        return [size for size, qty in self.inventory.items() if qty > 0]


class GarmentSummary(StrictSchema):
    """Compact garment view returned by catalog search."""

    id: str
    name: str
    category: GarmentCategory
    color: str
    price_usd: int
    fit: str
    in_stock_sizes: list[str]
    occasions: list[str]
    similarity_score: float = Field(ge=0.0, le=1.0)


class BagItem(StrictSchema):
    """Single line item inside a client's shopping bag."""

    product_id: str
    name: str
    color: str
    image: str
    size: str
    unit_price_usd: int = Field(gt=0)
    quantity: int = Field(ge=1, le=20)
    line_total_usd: int = Field(gt=0)


class ShoppingBag(StrictSchema):
    """Authoritative, server-computed shopping bag state."""

    client_id: str
    items: list[BagItem] = Field(default_factory=list)
    item_count: int = Field(default=0, ge=0)
    subtotal_usd: int = Field(default=0, ge=0)
    discount_code: str | None = None
    discount_percent: int = Field(default=0, ge=0, le=30)
    discount_amount_usd: int = Field(default=0, ge=0)
    total_usd: int = Field(default=0, ge=0)
    updated_at: str = ""


class OrderRecord(StrictSchema):
    """Persisted synthetic checkout order (no real payment is ever processed)."""

    order_id: str
    client_id: str
    items: list[BagItem]
    subtotal_usd: int
    discount_code: str | None = None
    discount_percent: int = 0
    discount_amount_usd: int = 0
    total_usd: int
    delivery_method: Literal["standard_courier", "express_courier", "atelier_pickup"]
    tailoring_note: str = ""
    status: Literal["confirmed_synthetic"] = "confirmed_synthetic"
    created_at: str


class MemoryEntry(StrictSchema):
    """PII-scrubbed long-term client preference memory."""

    memory_id: str
    client_id: str
    content: str
    category: Literal["sizing", "style", "occasion", "budget", "general"] = "general"
    redaction_method: str = "regex"
    created_at: str


# ---------------------------------------------------------------------------
# Tool Input Schemas
# ---------------------------------------------------------------------------


class SearchCatalogInput(StrictSchema):
    query: str = Field(default="", max_length=300)
    category: CatalogCategoryFilter = "all"
    max_price_usd: int | None = Field(default=None, ge=100, le=50000)
    season: str | None = Field(default=None, max_length=40)
    in_stock_size: str | None = Field(default=None, max_length=20)
    limit: int = Field(default=6, ge=1, le=10)


class InspectGarmentInput(StrictSchema):
    product_id: str = Field(min_length=3, max_length=32)


class CheckInventoryInput(StrictSchema):
    product_id: str = Field(min_length=3, max_length=32)
    size: str = Field(min_length=1, max_length=20)
    quantity: int = Field(default=1, ge=1, le=20)


class PublishLookbookInput(StrictSchema):
    look_title: str = Field(min_length=3, max_length=100)
    occasion: str = Field(min_length=2, max_length=120)
    product_ids: list[str] = Field(min_length=2, max_length=5)
    styling_note: str = Field(min_length=10, max_length=600)


class AddToBagInput(StrictSchema):
    product_id: str = Field(min_length=3, max_length=32)
    size: str = Field(min_length=1, max_length=20)
    quantity: int = Field(default=1, ge=1, le=5)


class RemoveFromBagInput(StrictSchema):
    product_id: str = Field(min_length=3, max_length=32)
    size: str | None = Field(default=None, max_length=20)


class ApplyDiscountInput(StrictSchema):
    promo_code: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    discount_percent: int = Field(ge=1, le=100)
    reason: str = Field(min_length=3, max_length=240)


class SubmitCheckoutInput(StrictSchema):
    delivery_method: Literal[
        "standard_courier", "express_courier", "atelier_pickup"
    ] = "standard_courier"
    tailoring_note: str = Field(default="", max_length=300)


class RecallPreferencesInput(StrictSchema):
    query: str = Field(default="style sizing preferences", min_length=1, max_length=240)
    limit: int = Field(default=6, ge=1, le=15)


# ---------------------------------------------------------------------------
# Tool Output Schemas
# ---------------------------------------------------------------------------


class SearchCatalogOutput(StrictSchema):
    status: Literal["success"] = "success"
    retrieval_backend: str
    matched_count: int = Field(ge=0)
    items: list[GarmentSummary]
    message: str


class InspectGarmentOutput(StrictSchema):
    status: Literal["success"] = "success"
    garment: Garment
    in_stock_sizes: list[str]
    message: str


class CheckInventoryOutput(StrictSchema):
    status: Literal["success"] = "success"
    product_id: str
    product_name: str
    requested_size: str
    requested_quantity: int
    available_quantity: int
    is_available: bool
    in_stock_sizes: list[str]
    message: str


class PublishLookbookOutput(StrictSchema):
    status: Literal["success"] = "success"
    look_title: str
    occasion: str
    product_ids: list[str]
    item_names: list[str]
    total_price_usd: int
    styling_note: str
    message: str


class BagMutationOutput(StrictSchema):
    status: Literal["success"] = "success"
    action: str
    bag: ShoppingBag
    message: str


class CheckoutOrderOutput(StrictSchema):
    status: Literal["success"] = "success"
    order: OrderRecord
    message: str


class LoyaltyProfileOutput(StrictSchema):
    status: Literal["success"] = "success"
    client_id: str
    display_label: str
    loyalty_tier: str
    points_balance: int
    standard_promo_code: str
    standard_discount_percent: int
    max_eligible_discount_percent: int
    hitl_discount_threshold_percent: int
    complimentary_alterations: bool
    message: str


class OrderHistoryOutput(StrictSchema):
    status: Literal["success"] = "success"
    client_id: str
    order_count: int
    orders: list[OrderRecord]
    message: str


class RecallPreferencesOutput(StrictSchema):
    status: Literal["success"] = "success"
    client_id: str
    memory_backend: str
    preferences: list[str]
    message: str


# ---------------------------------------------------------------------------
# Structured Agent Output Schemas (used by ADK output_schema & memory worker)
# ---------------------------------------------------------------------------


class RecommendedSize(StrictSchema):
    """Suggested in-stock size for a single garment in a curated lookbook."""

    product_id: str = Field(description="Verified Atelier Verve SKU ID.")
    size: str = Field(description="Verified in-stock size label for the SKU.")


class CuratedLookbookOutput(StrictSchema):
    """Validated final output of the outfit curation SequentialAgent pipeline."""

    look_title: str = Field(description="Editorial title for the curated outfit.")
    occasion: str = Field(description="Target occasion or setting.")
    product_ids: list[str] = Field(
        min_length=2,
        max_length=5,
        description="Verified, in-stock Atelier Verve product IDs.",
    )
    total_price_usd: int = Field(
        ge=0, description="Exact sum of the selected garments' catalog prices in USD."
    )
    within_budget: bool = Field(
        description="True when total_price_usd satisfies the requested budget (or no budget was given)."
    )
    critic_verdict: Literal["approved", "approved_with_notes"] = Field(
        description="Self-evaluation verdict from the look_critic_agent."
    )
    styling_note: str = Field(
        description="Concise 2-3 sentence explanation of palette, texture, and occasion fit."
    )
    recommended_sizes: list[RecommendedSize] = Field(
        default_factory=list,
        description="Optional list of verified in-stock size recommendations per SKU.",
    )


class ExtractedPreferenceItem(StrictSchema):
    """Single durable, non-PII preference extracted from a conversation turn."""

    content: str = Field(min_length=4, max_length=240)
    category: Literal["sizing", "style", "occasion", "budget", "general"] = "general"


class ExtractedPreferences(StrictSchema):
    """Structured output of the async Flash-Lite memory consolidation step."""

    preferences: list[ExtractedPreferenceItem] = Field(default_factory=list)


ALL_TOOL_SCHEMAS: dict[str, type[BaseModel]] = {
    "ToolErrorResponse": ToolErrorResponse,
    "PendingApprovalResponse": PendingApprovalResponse,
    "SearchCatalogInput": SearchCatalogInput,
    "SearchCatalogOutput": SearchCatalogOutput,
    "InspectGarmentInput": InspectGarmentInput,
    "InspectGarmentOutput": InspectGarmentOutput,
    "CheckInventoryInput": CheckInventoryInput,
    "CheckInventoryOutput": CheckInventoryOutput,
    "PublishLookbookInput": PublishLookbookInput,
    "PublishLookbookOutput": PublishLookbookOutput,
    "AddToBagInput": AddToBagInput,
    "RemoveFromBagInput": RemoveFromBagInput,
    "ApplyDiscountInput": ApplyDiscountInput,
    "SubmitCheckoutInput": SubmitCheckoutInput,
    "BagMutationOutput": BagMutationOutput,
    "CheckoutOrderOutput": CheckoutOrderOutput,
    "LoyaltyProfileOutput": LoyaltyProfileOutput,
    "OrderHistoryOutput": OrderHistoryOutput,
    "RecallPreferencesInput": RecallPreferencesInput,
    "RecallPreferencesOutput": RecallPreferencesOutput,
    "CuratedLookbookOutput": CuratedLookbookOutput,
    "ExtractedPreferences": ExtractedPreferences,
}


def export_all_json_schemas() -> dict[str, dict[str, Any]]:
    """Exports canonical JSON Schema dictionaries for all strict tool/agent models."""
    return {name: model.model_json_schema() for name, model in ALL_TOOL_SCHEMAS.items()}
