"""Static regression checks for golden eval datasets, EvalConfig, and manifest."""

from __future__ import annotations

import json

import yaml
from google.adk.evaluation.eval_config import (
    get_eval_metrics_from_config,
    get_evaluation_criteria_or_default,
)
from google.adk.evaluation.eval_set import EvalSet

from app.agent import build_text_app
from app.config import APP_NAME, REPO_ROOT, ROOT_AGENT_NAME, Settings


def test_adk_golden_evalset_and_config_validate(test_settings: Settings) -> None:
    evalset_path = REPO_ROOT / "evals" / "atelier_verve.evalset.json"
    config_path = REPO_ROOT / "evals" / "test_config.json"

    eval_set = EvalSet.model_validate_json(evalset_path.read_text(encoding="utf-8"))
    assert len(eval_set.eval_cases) >= 12
    eval_ids = [c.eval_id for c in eval_set.eval_cases]
    assert len(eval_ids) == len(set(eval_ids)), "Duplicate eval_id in golden dataset"

    root_agent = build_text_app(test_settings).root_agent
    known_tools = {t.name for t in root_agent.tools}  # type: ignore[union-attr]
    for case in eval_set.eval_cases:
        assert case.session_input is not None
        assert case.session_input.app_name == APP_NAME
        assert case.conversation
        for inv in case.conversation:
            assert inv.user_content.parts
            if inv.intermediate_data and hasattr(inv.intermediate_data, "tool_uses"):
                for call in inv.intermediate_data.tool_uses:
                    assert call.name in known_tools, (
                        f"Unknown expected tool '{call.name}' in {case.eval_id}"
                    )

    raw_cfg_text = config_path.read_text(encoding="utf-8")
    assert "gemini-2.5" not in raw_cfg_text, "Judge model must not use retired 2.5"
    assert "gemini-4-hydrogen" in raw_cfg_text

    eval_config = get_evaluation_criteria_or_default(str(config_path))
    metrics = get_eval_metrics_from_config(eval_config)
    metric_names = {m.metric_name for m in metrics}
    assert "tool_trajectory_avg_score" in metric_names
    assert "rubric_based_final_response_quality_v1" in metric_names
    assert "rubric_based_tool_use_quality_v1" in metric_names


def test_agents_cli_eval_dataset_and_manifest() -> None:
    dataset_path = REPO_ROOT / "tests" / "eval" / "datasets" / "basic-dataset.json"
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    cases = dataset["eval_cases"]
    assert len(cases) >= 6
    ids = [c["eval_case_id"] for c in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        assert case["prompt"]["role"] == "user"
        assert case["prompt"]["parts"][0]["text"]

    eval_yaml = yaml.safe_load(
        (REPO_ROOT / "tests" / "eval" / "eval_config.yaml").read_text(encoding="utf-8")
    )
    assert "custom_response_quality" in eval_yaml["metrics_to_run"]

    manifest = yaml.safe_load(
        (REPO_ROOT / "agents-cli-manifest.yaml").read_text(encoding="utf-8")
    )
    assert manifest["agent_directory"] == "app"
    assert manifest["framework"] == "google-adk"
    assert manifest["create_params"]["app_name"] == APP_NAME
    assert manifest["create_params"]["root_agent_name"] == ROOT_AGENT_NAME
