"""Root ``stylist_coordinator`` agent for text (``run_async``) and live (``run_live``).

Architectural notes:
- All three non-live specialists are mounted via ``AgentTool`` rather than
  ``sub_agents`` (``transfer_to_agent``). In ADK ``Runner.run_live()``,
  transferring to a non-live sub-agent closes the Live Avatar WebSocket and
  attempts to open a live session on the child model; ``AgentTool`` runs the
  specialist in a nested unary ``run_async()`` while keeping the 24 FPS avatar
  stream alive.
- All HITL-gated tools live directly on the root coordinator (not inside
  ``AgentTool``) because ``AgentTool`` cannot resume ``adk_request_confirmation``.
  In ``text`` mode they use native ADK ``require_confirmation``; in ``live``
  mode they use the server-enforced persisted pending-approval gate in
  :mod:`app.tools.approvals`.
"""

from __future__ import annotations

from typing import Literal

from google.adk.agents import LlmAgent
from google.adk.tools import AgentTool, FunctionTool
from google.genai import types

from app.agents.catalog_agent import build_catalog_discovery_agent
from app.agents.concierge_agent import build_client_concierge_agent
from app.agents.curation_pipeline import build_outfit_curation_pipeline
from app.config import ROOT_AGENT_NAME, Settings
from app.models.router import ModelTier, build_gemini_model
from app.prompts.constitutions import build_coordinator_constitution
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
)


def build_stylist_coordinator(
    settings: Settings,
    *,
    mode: Literal["text", "live"] = "text",
    live_location_override: str | None = None,
) -> LlmAgent:
    """Constructs a fresh ``stylist_coordinator`` root agent for ``text`` or ``live``."""
    is_live = mode == "live"
    model = build_gemini_model(
        ModelTier.LIVE_AVATAR if is_live else ModelTier.FAST,
        settings,
        location_override=live_location_override if is_live else None,
    )

    catalog_tool = AgentTool(agent=build_catalog_discovery_agent(settings))
    curation_tool = AgentTool(agent=build_outfit_curation_pipeline(settings))
    concierge_tool = AgentTool(agent=build_client_concierge_agent(settings))

    if is_live:
        # Keep the avatar conversational while non-live specialists execute.
        for specialist in (catalog_tool, curation_tool, concierge_tool):
            specialist.behavior = types.Behavior.NON_BLOCKING

    # Native ADK HITL confirmation in text/run_async mode; in live mode, the
    # tools themselves persist a PendingApprovalRecord and block mutation until
    # POST /api/approvals/{id}/decide is invoked by a human.
    clear_bag_tool = FunctionTool(
        clear_entire_shopping_bag,
        require_confirmation=not is_live,
    )
    apply_discount_tool = FunctionTool(
        apply_vip_loyalty_discount,
        require_confirmation=False if is_live else needs_discount_confirmation,
    )
    checkout_tool = FunctionTool(
        submit_checkout_order,
        require_confirmation=not is_live,
    )

    return LlmAgent(
        name=ROOT_AGENT_NAME,
        model=model,
        description=(
            "Julian, Lead Personal Stylist at Atelier Verve — coordinates "
            "catalog discovery, multi-step outfit curation with self-evaluation, "
            "client loyalty/memory recall, shopping bag actions, and HITL-gated "
            "discounts and synthetic checkout."
        ),
        instruction=build_coordinator_constitution(mode),
        tools=[
            catalog_tool,
            curation_tool,
            concierge_tool,
            FunctionTool(inspect_garment_specifications),
            FunctionTool(check_garment_size_inventory),
            FunctionTool(publish_curated_outfit_lookbook),
            FunctionTool(get_shopping_bag_summary),
            FunctionTool(add_garment_to_shopping_bag),
            FunctionTool(remove_garment_from_shopping_bag),
            clear_bag_tool,
            apply_discount_tool,
            checkout_tool,
        ],
    )
