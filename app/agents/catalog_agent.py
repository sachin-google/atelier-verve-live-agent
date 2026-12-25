"""Catalog Discovery specialist agent (routed to ``ModelTier.FAST``)."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool

from app.config import Settings
from app.models.router import ModelTier, build_gemini_model
from app.prompts.constitutions import CATALOG_AGENT_CONSTITUTION
from app.tools.catalog_tools import (
    check_garment_size_inventory,
    inspect_garment_specifications,
    search_apparel_catalog_by_style,
)


def build_catalog_discovery_agent(settings: Settings) -> LlmAgent:
    """Builds the semantic catalog search and inventory specialist."""
    return LlmAgent(
        name="catalog_discovery_agent",
        model=build_gemini_model(ModelTier.FAST, settings),
        description=(
            "Searches and compares Atelier Verve garments using semantic vector "
            "search, fabric/occasion/season/price filters, and exact per-size "
            "inventory checks. Invoke for browsing, comparisons, or 'what do you "
            "have for...' questions."
        ),
        instruction=CATALOG_AGENT_CONSTITUTION,
        tools=[
            FunctionTool(search_apparel_catalog_by_style),
            FunctionTool(inspect_garment_specifications),
            FunctionTool(check_garment_size_inventory),
        ],
    )
