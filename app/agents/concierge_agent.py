"""Client Concierge specialist agent (routed to ``ModelTier.FAST``)."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool

from app.config import Settings
from app.models.router import ModelTier, build_gemini_model
from app.prompts.constitutions import CONCIERGE_AGENT_CONSTITUTION
from app.tools.concierge_tools import (
    lookup_client_loyalty_profile,
    lookup_client_order_history,
    recall_client_style_preferences,
)


def build_client_concierge_agent(settings: Settings) -> LlmAgent:
    """Builds the read-only loyalty, order history, and memory-recall specialist."""
    return LlmAgent(
        name="client_concierge_agent",
        model=build_gemini_model(ModelTier.FAST, settings),
        description=(
            "Retrieves the active client's loyalty tier, points, eligible promo "
            "codes, past synthetic orders, and remembered cross-session style "
            "and sizing preferences."
        ),
        instruction=CONCIERGE_AGENT_CONSTITUTION,
        tools=[
            FunctionTool(lookup_client_loyalty_profile),
            FunctionTool(lookup_client_order_history),
            FunctionTool(recall_client_style_preferences),
        ],
    )
