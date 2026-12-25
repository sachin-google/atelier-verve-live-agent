"""Strategic model routing across Gemini Live, Fast, Planning, and Lightweight tiers.

Routes each workload to the most appropriate public GA Gemini model and its
compatible endpoint region:
- ``LIVE_AVATAR``: ``gemini-3.8-live`` on ``us-central1`` (public ``v1`` API;
  ``global`` is not supported for 3.8 Live).
- ``FAST``: ``gemini-4-hydrogen`` on ``global`` for text coordination, catalog
  discovery, concierge lookups, and the self-evaluation critic.
- ``PLANNING``: ``gemini-4-neon`` on ``global`` for multi-constraint wardrobe
  and outfit curation planning.
- ``LIGHTWEIGHT``: ``gemini-3.5-flash-lite`` on ``global`` for history
  compaction summaries and background async memory extraction.
- ``EMBEDDING``: ``gemini-embedding-001`` on ``us-central1`` for 768-d catalog
  vector retrieval.

All model IDs and locations are configurable via environment variables.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from google.adk.models import Gemini
from google.genai import types

from app.config import Settings, get_settings


class ModelTier(StrEnum):
    """Logical model capability tiers used across the multi-agent system."""

    LIVE_AVATAR = "live_avatar"
    FAST = "fast"
    PLANNING = "planning"
    LIGHTWEIGHT = "lightweight"
    EMBEDDING = "embedding"


@dataclass(frozen=True)
class ModelRouteSpec:
    """Resolved model routing specification for a single capability tier."""

    tier: ModelTier
    model_id: str
    location: str
    api_version: str
    rationale: str


def get_routing_table(
    settings: Settings | None = None,
) -> dict[ModelTier, ModelRouteSpec]:
    """Returns the active strategic model routing table."""
    cfg = settings or get_settings()
    return {
        ModelTier.LIVE_AVATAR: ModelRouteSpec(
            tier=ModelTier.LIVE_AVATAR,
            model_id=cfg.live_model_id,
            location=cfg.live_model_location,
            api_version=cfg.live_api_version,
            rationale="Sub-second bidirectional voice, webcam grounding, and 24 FPS Live Avatar video.",
        ),
        ModelTier.FAST: ModelRouteSpec(
            tier=ModelTier.FAST,
            model_id=cfg.fast_model_id,
            location=cfg.google_cloud_location,
            api_version="v1",
            rationale="Low-latency, high-volume text coordination, catalog search, concierge, and critic checks.",
        ),
        ModelTier.PLANNING: ModelRouteSpec(
            tier=ModelTier.PLANNING,
            model_id=cfg.planning_model_id,
            location=cfg.google_cloud_location,
            api_version="v1",
            rationale="Deep multi-constraint reasoning for occasion, budget, palette, and wardrobe planning.",
        ),
        ModelTier.LIGHTWEIGHT: ModelRouteSpec(
            tier=ModelTier.LIGHTWEIGHT,
            model_id=cfg.lightweight_model_id,
            location=cfg.google_cloud_location,
            api_version="v1",
            rationale="Cost-efficient event-history compaction and async client-preference extraction.",
        ),
        ModelTier.EMBEDDING: ModelRouteSpec(
            tier=ModelTier.EMBEDDING,
            model_id=cfg.embedding_model_id,
            location=cfg.embedding_location,
            api_version="v1",
            rationale="Dense 768-dimensional semantic vectors for catalog similarity search.",
        ),
    }


def supports_explicit_context_cache(model_id: str) -> bool:
    """Returns True when a model family supports ADK explicit ``ContextCacheConfig``.

    Gemini 3.x non-live models support explicit context caching (min 4,096 tokens);
    Gemini 4 models and Live models do not use explicit ``ContextCacheConfig``.
    """
    lowered = model_id.strip().lower()
    if "live" in lowered or "embedding" in lowered:
        return False
    return lowered.startswith("gemini-3.")


def build_client_kwargs(
    tier: ModelTier,
    settings: Settings | None = None,
    *,
    location_override: str | None = None,
) -> dict[str, Any]:
    """Builds ``google.genai.Client`` keyword arguments for a specific tier."""
    cfg = settings or get_settings()
    spec = get_routing_table(cfg)[tier]
    location = location_override or spec.location
    kwargs: dict[str, Any] = {
        "enterprise": cfg.google_genai_use_enterprise,
        "location": location,
        "http_options": types.HttpOptions(api_version=spec.api_version),
    }
    if cfg.resolved_project_id:
        kwargs["project"] = cfg.resolved_project_id
    return kwargs


def build_gemini_model(
    tier: ModelTier,
    settings: Settings | None = None,
    *,
    location_override: str | None = None,
) -> Gemini:
    """Constructs an ADK :class:`Gemini` model pinned to the tier's region and API version.

    Note: ``Gemini.speech_config`` is intentionally left ``None`` on the live tier
    so per-session ``RunConfig.speech_config`` (prebuilt or custom voice) is never
    overwritten during ``Gemini.connect()``.
    """
    cfg = settings or get_settings()
    spec = get_routing_table(cfg)[tier]
    if tier == ModelTier.EMBEDDING:
        raise ValueError("Use app.storage.embeddings for the EMBEDDING tier.")
    return Gemini(
        model=spec.model_id,
        client_kwargs=build_client_kwargs(
            tier, cfg, location_override=location_override
        ),
    )
