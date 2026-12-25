"""ADK ``App`` and ``root_agent`` entrypoints for Atelier Verve.

Compatible with:
- ``adk web .`` / ``adk run app`` / ``adk eval app ...``
- ``agents-cli playground`` / ``agents-cli run`` / ``agents-cli eval run``
- :mod:`app.fast_api_app` (which mounts both ``build_text_app`` and
  ``build_live_app``).
"""

from __future__ import annotations

from google.adk.apps import App, ResumabilityConfig

from app.agents.coordinator import build_stylist_coordinator
from app.config import APP_NAME, Settings, get_settings
from app.memory.compaction import build_compaction_config, build_context_cache_config
from app.plugins.registry import build_plugins


def build_text_app(settings: Settings | None = None) -> App:
    """Builds the resumable ADK ``App`` for text/REST, ``adk web``, and evals."""
    cfg = settings or get_settings()
    coordinator = build_stylist_coordinator(cfg, mode="text")
    return App(
        name=APP_NAME,
        root_agent=coordinator,
        plugins=build_plugins(cfg, mode="text"),
        events_compaction_config=build_compaction_config(cfg),
        context_cache_config=build_context_cache_config(cfg.fast_model_id),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )


def build_live_app(
    settings: Settings | None = None,
    *,
    live_location_override: str | None = None,
) -> App:
    """Builds the ADK ``App`` for real-time ``gemini-3.8-live`` avatar streaming."""
    cfg = settings or get_settings()
    coordinator = build_stylist_coordinator(
        cfg,
        mode="live",
        live_location_override=live_location_override,
    )
    return App(
        name=APP_NAME,
        root_agent=coordinator,
        plugins=build_plugins(cfg, mode="live"),
        events_compaction_config=build_compaction_config(cfg),
        context_cache_config=None,
    )


# Default module-level exports discovered by ADK CLI and Agents CLI.
app: App = build_text_app()
root_agent = app.root_agent
