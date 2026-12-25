"""Multi-step outfit curation pipeline: ``SequentialAgent`` + ``LoopAgent``.

Combines:
1. ``curation_refinement_loop`` (``LoopAgent``, ``max_iterations=2``):
   - ``wardrobe_planner_agent`` (``ModelTier.PLANNING`` / ``gemini-4-neon``):
     designs a cohesive 2-to-5-piece outfit from verified catalog items and
     client preferences, revising on any critic feedback.
   - ``look_critic_agent`` (``ModelTier.FAST`` / ``gemini-4-hydrogen``):
     independent self-evaluation gate auditing grounding, price arithmetic,
     budget, stock/sizing, occasion/palette harmony, and policy; calls
     ``approve_curated_outfit_and_exit`` to escalate out on pass.
2. ``lookbook_formatter_agent`` (``ModelTier.FAST`` / ``gemini-4-hydrogen``):
   emits a strictly validated :class:`CuratedLookbookOutput` JSON payload via
   ADK ``output_schema``.

Wrapped in ``AgentTool`` by the coordinator so ``Runner.run_live()`` keeps the
Live Avatar WebSocket open while this non-live pipeline runs.
"""

from __future__ import annotations

from google.adk.agents import LlmAgent, LoopAgent, SequentialAgent
from google.adk.tools import FunctionTool

from app.config import Settings
from app.models.router import ModelTier, build_gemini_model
from app.models.schemas import CuratedLookbookOutput
from app.prompts.constitutions import (
    LOOK_CRITIC_CONSTITUTION,
    LOOKBOOK_FORMATTER_CONSTITUTION,
    WARDROBE_PLANNER_CONSTITUTION,
)
from app.tools.catalog_tools import (
    check_garment_size_inventory,
    inspect_garment_specifications,
    search_apparel_catalog_by_style,
)
from app.tools.concierge_tools import recall_client_style_preferences
from app.tools.critic_tools import approve_curated_outfit_and_exit


def build_outfit_curation_pipeline(settings: Settings) -> SequentialAgent:
    """Builds the planner -> self-eval critic -> structured formatter pipeline."""
    planner = LlmAgent(
        name="wardrobe_planner_agent",
        model=build_gemini_model(ModelTier.PLANNING, settings),
        description=(
            "Senior wardrobe planner generating grounded, budget-aware, "
            "multi-piece outfit drafts and revising them on critic feedback."
        ),
        instruction=WARDROBE_PLANNER_CONSTITUTION,
        tools=[
            FunctionTool(search_apparel_catalog_by_style),
            FunctionTool(check_garment_size_inventory),
            FunctionTool(recall_client_style_preferences),
        ],
        output_key="outfit_draft",
    )

    critic = LlmAgent(
        name="look_critic_agent",
        model=build_gemini_model(ModelTier.FAST, settings),
        description=(
            "Self-evaluation critic verifying SKU grounding, price math, budget, "
            "in-stock sizing, occasion/season harmony, and policy compliance."
        ),
        instruction=LOOK_CRITIC_CONSTITUTION,
        tools=[
            FunctionTool(inspect_garment_specifications),
            FunctionTool(check_garment_size_inventory),
            FunctionTool(approve_curated_outfit_and_exit),
        ],
        output_key="look_critique",
    )

    refinement_loop = LoopAgent(
        name="curation_refinement_loop",
        description=(
            "Iterative planner-and-critic refinement loop (exits on first pass "
            "when approved; performs at most one revision pass)."
        ),
        sub_agents=[planner, critic],
        max_iterations=2,
    )

    formatter = LlmAgent(
        name="lookbook_formatter_agent",
        model=build_gemini_model(ModelTier.FAST, settings),
        description=(
            "Formats the verified outfit draft into the strict "
            "CuratedLookbookOutput JSON schema."
        ),
        instruction=LOOKBOOK_FORMATTER_CONSTITUTION,
        output_schema=CuratedLookbookOutput,
        output_key="curated_lookbook",
    )

    return SequentialAgent(
        name="outfit_curation_pipeline",
        description=(
            "Designs and self-evaluates a coordinated 2-to-5-piece Atelier Verve "
            "outfit for an occasion, season, budget, and client preferences "
            "(planner + quality critic + strict JSON output). Pass the occasion, "
            "any budget limit, season, and requested sizes in the request."
        ),
        sub_agents=[refinement_loop, formatter],
    )
