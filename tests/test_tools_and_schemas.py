"""Tests for tool docstrings, naming, strict JSON schemas, guided errors, and bag math."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest
from google.adk.tools import FunctionTool
from pydantic import ValidationError

from app.models.schemas import (
    AddToBagInput,
    CuratedLookbookOutput,
    RecommendedSize,
    SearchCatalogInput,
    export_all_json_schemas,
)
from app.tools.bag_tools import (
    add_garment_to_shopping_bag,
    apply_vip_loyalty_discount,
    clear_entire_shopping_bag,
    get_shopping_bag_summary,
    remove_garment_from_shopping_bag,
    submit_checkout_order,
)
from app.tools.catalog_tools import (
    check_garment_size_inventory,
    inspect_garment_specifications,
    publish_curated_outfit_lookbook,
    search_apparel_catalog_by_style,
)
from app.tools.concierge_tools import (
    lookup_client_loyalty_profile,
    lookup_client_order_history,
    recall_client_style_preferences,
)
from app.tools.context import RuntimeContainer, bind_request_context
from app.tools.critic_tools import approve_curated_outfit_and_exit
from scripts.export_schemas import validate_strict_schemas

ALL_TOOL_FUNCTIONS = [
    search_apparel_catalog_by_style,
    inspect_garment_specifications,
    check_garment_size_inventory,
    publish_curated_outfit_lookbook,
    get_shopping_bag_summary,
    add_garment_to_shopping_bag,
    remove_garment_from_shopping_bag,
    clear_entire_shopping_bag,
    apply_vip_loyalty_discount,
    submit_checkout_order,
    lookup_client_loyalty_profile,
    lookup_client_order_history,
    recall_client_style_preferences,
    approve_curated_outfit_and_exit,
]


def test_all_tools_have_descriptive_names_and_google_docstrings() -> None:
    generic_names = {"search", "get", "update", "update_cart", "manage_bag", "query"}
    for fn in ALL_TOOL_FUNCTIONS:
        name = fn.__name__
        assert name not in generic_names
        assert len(name.split("_")) >= 3, f"Tool name '{name}' should be specific"

        doc = inspect.getdoc(fn) or ""
        assert len(doc) >= 120, f"Docstring too short for {name}"
        assert "Args:" in doc, f"Missing Args: section in {name}"
        assert "Returns:" in doc, f"Missing Returns: section in {name}"

        sig = inspect.signature(fn)
        for param_name in sig.parameters:
            assert f"{param_name}:" in doc, (
                f"Parameter '{param_name}' undocumented in {name}"
            )

        decl = FunctionTool(fn)._get_declaration()
        assert decl is not None
        schema = decl.parameters_json_schema or {}
        props = schema.get("properties", {})
        assert "tool_context" not in props, f"tool_context leaked into {name} schema"


def test_all_exported_json_schemas_are_strict() -> None:
    schemas = export_all_json_schemas()
    assert len(schemas) >= 20
    assert validate_strict_schemas(schemas) == []

    with pytest.raises(ValidationError):
        AddToBagInput.model_validate(
            {"product_id": "blazer-01", "size": "M", "price_usd": 1}
        )
    with pytest.raises(ValidationError):
        SearchCatalogInput.model_validate({"category": "spacesuits"})

    look = CuratedLookbookOutput(
        look_title="Coastal Edit",
        occasion="Summer resort",
        product_ids=["shirt-05", "trouser-03"],
        total_price_usd=910,
        within_budget=True,
        critic_verdict="approved",
        styling_note="Breathable olive linen paired with warm sand taupe trousers.",
        recommended_sizes=[
            RecommendedSize(product_id="shirt-05", size="M"),
            RecommendedSize(product_id="trouser-03", size="32"),
        ],
    )
    assert look.recommended_sizes[0].size == "M"


async def test_guided_errors_never_silently_fallback(runtime: RuntimeContainer) -> None:
    del runtime
    with bind_request_context(client_id="client-err", session_id="s-err", mode="text"):
        unknown = await inspect_garment_specifications("jacket-99")
        assert unknown["status"] == "error"
        assert unknown["error_code"] == "GARMENT_NOT_FOUND"
        assert "garment" not in unknown
        assert "blazer-01" in unknown["valid_options"]
        assert unknown["recovery_instruction"]

        bad_cat = await search_apparel_catalog_by_style(category="hats")
        assert bad_cat["status"] == "error"
        assert bad_cat["error_code"] == "INVALID_TOOL_ARGUMENTS"
        assert "tailoring" in bad_cat["valid_options"]

        no_match = await search_apparel_catalog_by_style(max_price_usd=150)
        assert no_match["status"] == "error"
        assert no_match["error_code"] == "NO_MATCHING_GARMENTS"

        bad_size = await add_garment_to_shopping_bag("blazer-01", "XXXL")
        assert bad_size["status"] == "error"
        assert bad_size["error_code"] == "INVALID_GARMENT_SIZE"
        assert bad_size["valid_options"] == ["S", "M", "L", "XL"]

        oos_tux = await check_garment_size_inventory("tuxedo-08", "XL")
        assert oos_tux["status"] == "success"
        assert oos_tux["is_available"] is False
        assert oos_tux["available_quantity"] == 0
        assert oos_tux["in_stock_sizes"] == ["S", "M", "L"]

        oos_add = await add_garment_to_shopping_bag("loafer-04", "44")
        assert oos_add["status"] == "error"
        assert oos_add["error_code"] == "INSUFFICIENT_INVENTORY"
        assert oos_add["retryable"] is False
        assert "44" not in oos_add["valid_options"]

        empty_disc = await apply_vip_loyalty_discount("VERVE-WELCOME10", 10, "welcome")
        assert empty_disc["error_code"] == "EMPTY_SHOPPING_BAG"

        empty_checkout = await submit_checkout_order()
        assert empty_checkout["error_code"] == "EMPTY_SHOPPING_BAG"

        empty_clear = await clear_entire_shopping_bag()
        assert empty_clear["error_code"] == "EMPTY_SHOPPING_BAG"

        missing_remove = await remove_garment_from_shopping_bag("knit-02")
        assert missing_remove["error_code"] == "ITEM_NOT_IN_BAG"

        dup_look = await publish_curated_outfit_lookbook(
            look_title="Duplicate",
            occasion="Dinner",
            product_ids=["blazer-01", "blazer-01"],
            styling_note="Should reject duplicate SKUs in a single lookbook.",
        )
        assert dup_look["error_code"] == "INSUFFICIENT_DISTINCT_GARMENTS"


async def test_critic_inspect_suppresses_spotlight_ui_event(
    runtime: RuntimeContainer,
) -> None:
    del runtime
    events: list[dict[str, object]] = []
    critic_ctx = SimpleNamespace(agent_name="look_critic_agent", state={}, session=None)
    coord_ctx = SimpleNamespace(
        agent_name="stylist_coordinator", state={}, session=None
    )
    with bind_request_context(
        client_id="client-ui", session_id="s-ui", mode="text", ui_collector=events
    ):
        res1 = await inspect_garment_specifications(
            "blazer-01", tool_context=critic_ctx
        )  # type: ignore[arg-type]
        assert res1["status"] == "success"
        assert events == []

        res2 = await inspect_garment_specifications("blazer-01", tool_context=coord_ctx)  # type: ignore[arg-type]
        assert res2["status"] == "success"
        assert len(events) == 1
        assert events[0]["event"] == "product_spotlight"


async def test_server_computed_bag_math_and_concierge_tools(
    runtime: RuntimeContainer,
) -> None:
    del runtime
    with bind_request_context(client_id="client-alex", session_id="s-bag", mode="text"):
        add1 = await add_garment_to_shopping_bag("blazer-01", "L", quantity=1)
        assert add1["bag"]["subtotal_usd"] == 1280

        add2 = await add_garment_to_shopping_bag("knit-02", "L", quantity=2)
        assert add2["bag"]["item_count"] == 3
        assert add2["bag"]["subtotal_usd"] == 2560  # 1280 + 2*640

        disc = await apply_vip_loyalty_discount("verve-gold15", 15, "Gold VIP")
        assert disc["status"] == "success"
        assert disc["bag"]["discount_code"] == "VERVE-GOLD15"
        assert disc["bag"]["discount_amount_usd"] == 384
        assert disc["bag"]["total_usd"] == 2176

        rem = await remove_garment_from_shopping_bag("knit-02")
        assert rem["bag"]["subtotal_usd"] == 1280
        assert rem["bag"]["discount_amount_usd"] == 192
        assert rem["bag"]["total_usd"] == 1088

        look = await publish_curated_outfit_lookbook(
            look_title="Boardroom to Dinner",
            occasion="Evening dinner",
            product_ids=["blazer-01", "trouser-03", "shirt-07"],
            styling_note="Midnight navy tailoring over crisp white poplin and taupe wool.",
        )
        assert look["total_price_usd"] == 1280 + 490 + 320

        profile = await lookup_client_loyalty_profile()
        assert profile["loyalty_tier"] == "Gold"
        assert profile["points_balance"] == 4200
        assert profile["standard_promo_code"] == "VERVE-GOLD15"

        prefs = await recall_client_style_preferences("jacket size")
        assert any("size L" in p for p in prefs["preferences"])

        order_res = await submit_checkout_order(
            delivery_method="atelier_pickup",
            tailoring_note="Hem sleeves slightly; contact me at alex@example.com",
        )
        assert order_res["status"] == "success"
        assert order_res["order"]["total_usd"] == 1088
        assert "alex@example.com" not in order_res["order"]["tailoring_note"]
        assert "[REDACTED_EMAIL]" in order_res["order"]["tailoring_note"]

        summary = await get_shopping_bag_summary()
        assert summary["bag"]["item_count"] == 0
        assert summary["bag"]["discount_code"] is None

        history = await lookup_client_order_history()
        assert history["order_count"] == 1
        assert history["orders"][0]["order_id"] == order_res["order"]["order_id"]


def test_critic_exit_tool_sets_escalate_and_validates_verdict() -> None:
    ctx = SimpleNamespace(actions=SimpleNamespace(escalate=False), state={})
    bad = approve_curated_outfit_and_exit(verdict="maybe", tool_context=ctx)  # type: ignore[arg-type]
    assert bad["status"] == "error"
    assert ctx.actions.escalate is False

    ok = approve_curated_outfit_and_exit(
        verdict="approved",
        notes="All 5 checks verified.",
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert ok["status"] == "approved"
    assert ctx.actions.escalate is True
    assert "APPROVED:" in ctx.state["look_critique"]
