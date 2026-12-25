"""Atelier Verve ADK tools with strict schemas, guided errors, and HITL hooks."""

from app.tools.bag_tools import (
    add_garment_to_shopping_bag,
    apply_vip_loyalty_discount,
    clear_entire_shopping_bag,
    get_shopping_bag_summary,
    needs_discount_confirmation,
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
from app.tools.critic_tools import approve_curated_outfit_and_exit

__all__ = [
    "add_garment_to_shopping_bag",
    "apply_vip_loyalty_discount",
    "approve_curated_outfit_and_exit",
    "check_garment_size_inventory",
    "clear_entire_shopping_bag",
    "get_shopping_bag_summary",
    "inspect_garment_specifications",
    "lookup_client_loyalty_profile",
    "lookup_client_order_history",
    "needs_discount_confirmation",
    "publish_curated_outfit_lookbook",
    "recall_client_style_preferences",
    "remove_garment_from_shopping_bag",
    "search_apparel_catalog_by_style",
    "submit_checkout_order",
]
