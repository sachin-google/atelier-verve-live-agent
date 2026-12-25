"""Tests for ADK multi-agent topology, model routing, and fail-closed secrets."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.adk.agents import LlmAgent, LoopAgent, SequentialAgent
from google.adk.tools import AgentTool, FunctionTool
from google.genai import types

from app.agent import build_live_app, build_text_app
from app.config import Settings
from app.models.router import ModelTier, build_gemini_model, get_routing_table
from app.models.schemas import CuratedLookbookOutput
from app.secrets import (
    SecretConfigurationError,
    normalize_secret_version_name,
    resolve_auth_secrets,
)


def test_multi_agent_topology_text_and_live(test_settings: Settings) -> None:
    text_app = build_text_app(test_settings)
    live_app = build_live_app(test_settings)

    assert text_app.resumability_config is not None
    assert text_app.resumability_config.is_resumable is True
    assert text_app.events_compaction_config is not None

    text_root = text_app.root_agent
    live_root = live_app.root_agent
    assert isinstance(text_root, LlmAgent)
    assert isinstance(live_root, LlmAgent)
    # Non-live specialists must be wrapped in AgentTool, never sub_agents, on live root.
    assert live_root.sub_agents == []
    assert text_root.sub_agents == []

    live_agent_tools = {
        t.agent.name: t for t in live_root.tools if isinstance(t, AgentTool)
    }
    assert set(live_agent_tools) == {
        "catalog_discovery_agent",
        "outfit_curation_pipeline",
        "client_concierge_agent",
    }
    for specialist in live_agent_tools.values():
        assert specialist.behavior == types.Behavior.NON_BLOCKING

    pipeline = live_agent_tools["outfit_curation_pipeline"].agent
    assert isinstance(pipeline, SequentialAgent)
    assert len(pipeline.sub_agents) == 2
    loop, formatter = pipeline.sub_agents
    assert isinstance(loop, LoopAgent)
    assert loop.max_iterations == 2
    assert [a.name for a in loop.sub_agents] == [
        "wardrobe_planner_agent",
        "look_critic_agent",
    ]
    planner, critic = loop.sub_agents
    assert isinstance(planner, LlmAgent) and isinstance(critic, LlmAgent)
    assert planner.model.model == test_settings.planning_model_id  # type: ignore[union-attr]
    assert critic.model.model == test_settings.fast_model_id  # type: ignore[union-attr]
    assert isinstance(formatter, LlmAgent)
    assert formatter.output_schema is CuratedLookbookOutput

    # Text mode uses native ADK require_confirmation on HITL tools; live uses persisted gate.
    text_ft = {t.name: t for t in text_root.tools if isinstance(t, FunctionTool)}
    live_ft = {t.name: t for t in live_root.tools if isinstance(t, FunctionTool)}
    assert text_ft["submit_checkout_order"]._require_confirmation is True
    assert text_ft["clear_entire_shopping_bag"]._require_confirmation is True
    assert callable(text_ft["apply_vip_loyalty_discount"]._require_confirmation)
    assert live_ft["submit_checkout_order"]._require_confirmation is False
    assert live_ft["clear_entire_shopping_bag"]._require_confirmation is False
    assert live_ft["apply_vip_loyalty_discount"]._require_confirmation is False


def test_five_tier_model_routing_and_live_v1_api(test_settings: Settings) -> None:
    cfg = test_settings.model_copy(update={"google_cloud_project": "demo-project"})
    table = get_routing_table(cfg)
    assert set(table) == set(ModelTier)
    assert table[ModelTier.LIVE_AVATAR].model_id == "gemini-3.8-live"
    assert table[ModelTier.LIVE_AVATAR].location == "us-central1"
    assert table[ModelTier.LIVE_AVATAR].api_version == "v1"
    assert table[ModelTier.FAST].model_id == "gemini-4-hydrogen"
    assert table[ModelTier.FAST].location == "global"
    assert table[ModelTier.PLANNING].model_id == "gemini-4-neon"
    assert table[ModelTier.PLANNING].location == "global"
    assert table[ModelTier.LIGHTWEIGHT].model_id == "gemini-3.5-flash-lite"
    assert table[ModelTier.LIGHTWEIGHT].location == "global"
    assert table[ModelTier.EMBEDDING].model_id == "gemini-embedding-001"
    assert table[ModelTier.EMBEDDING].location == "us-central1"

    live_model = build_gemini_model(ModelTier.LIVE_AVATAR, cfg)
    assert live_model.speech_config is None
    assert live_model._live_api_client._api_client._http_options.api_version == "v1"

    with pytest.raises(ValueError):
        build_gemini_model(ModelTier.EMBEDDING, cfg)


def test_resolve_auth_secrets_fail_closed_and_secret_manager(
    test_settings: Settings,
) -> None:
    missing = test_settings.model_copy(
        update={"app_password": "", "session_signing_key": ""}
    )
    with pytest.raises(SecretConfigurationError, match="APP_PASSWORD"):
        resolve_auth_secrets(missing)

    placeholder = test_settings.model_copy(update={"app_password": "changeme"})
    with pytest.raises(SecretConfigurationError, match="placeholder"):
        resolve_auth_secrets(placeholder)

    short_key = test_settings.model_copy(update={"session_signing_key": "too-short"})
    with pytest.raises(SecretConfigurationError, match="SESSION_SIGNING_KEY"):
        resolve_auth_secrets(short_key)

    assert (
        normalize_secret_version_name("my-secret", "demo-proj")
        == "projects/demo-proj/secrets/my-secret/versions/latest"
    )

    sm_cfg = test_settings.model_copy(
        update={
            "google_cloud_project": "demo-proj",
            "app_password": "",
            "session_signing_key": "",
            "app_password_secret_id": "atelier-verve-app-password",
            "session_signing_key_secret_id": "atelier-verve-session-signing-key",
        }
    )
    mock_sm = MagicMock()

    def _access(request: dict[str, str]) -> SimpleNamespace:
        name = request["name"]
        val = (
            b"sm-generated-password-7788\n"
            if "app-password" in name
            else b"sm-generated-signing-key-32-chars!\n"
        )
        return SimpleNamespace(payload=SimpleNamespace(data=val))

    mock_sm.access_secret_version.side_effect = _access
    resolved = resolve_auth_secrets(sm_cfg, client=mock_sm)
    assert resolved.source == "secret_manager"
    assert resolved.app_password == "sm-generated-password-7788"
    assert "sm-generated-password-7788" not in repr(resolved)
