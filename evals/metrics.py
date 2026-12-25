"""Guardrail-safe wrapper around ADK's rubric-based final response evaluator.

In ADK 2.17.1, when a ``before_model_callback`` guardrail plugin (such as
``AtelierPolicyGuardrailPlugin`` or ``ModelArmorPlugin``) blocks a prompt
injection before the LLM is called, ADK's internal request interceptor does not
record the agent in ``Invocation.app_details.agent_details``, causing
``RubricBasedFinalResponseQualityV1Evaluator`` to raise
``ValueError: '<agent>' not found in the agentic system``.

This wrapper backfills the coordinator's real system constitution only for
those short-circuited invocations and delegates scoring unchanged to ADK's
``RubricBasedFinalResponseQualityV1Evaluator``.
"""

from __future__ import annotations

from google.adk.evaluation.app_details import AgentDetails, AppDetails
from google.adk.evaluation.eval_case import (
    ConversationScenario,
    Invocation,
    InvocationEvents,
)
from google.adk.evaluation.eval_metrics import EvalMetric, RubricsBasedCriterion
from google.adk.evaluation.evaluator import EvaluationResult
from google.adk.evaluation.rubric_based_final_response_quality_v1 import (
    RubricBasedFinalResponseQualityV1Evaluator,
)

from app.config import ROOT_AGENT_NAME
from app.prompts.constitutions import build_coordinator_constitution


def _ensure_app_details(invocation: Invocation) -> Invocation:
    """Backfills ``agent_details`` when a guardrail short-circuited before the LLM."""
    details = invocation.app_details
    if details is None:
        return invocation

    author = ROOT_AGENT_NAME
    if (
        isinstance(invocation.intermediate_data, InvocationEvents)
        and invocation.intermediate_data.invocation_events
    ):
        author = invocation.intermediate_data.invocation_events[0].author or author

    if author in details.agent_details:
        return invocation

    updated_agents = dict(details.agent_details)
    updated_agents[author] = AgentDetails(
        name=author,
        instructions=build_coordinator_constitution("text"),
        tool_declarations=[],
    )
    return invocation.model_copy(
        update={"app_details": AppDetails(agent_details=updated_agents)}
    )


async def evaluate_guardrail_safe_rubric_quality(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None = None,
    conversation_scenario: ConversationScenario | None = None,
) -> EvaluationResult:
    """Evaluates ``rubric_based_final_response_quality_v1`` safely on blocked turns."""
    metric = eval_metric.model_copy(deep=True)
    if metric.criterion is not None and not isinstance(
        metric.criterion, RubricsBasedCriterion
    ):
        metric.criterion = RubricsBasedCriterion.model_validate(
            metric.criterion.model_dump()
        )
    if metric.threshold is None and metric.criterion is not None:
        metric.threshold = metric.criterion.threshold

    normalized = [_ensure_app_details(inv) for inv in actual_invocations]
    evaluator = RubricBasedFinalResponseQualityV1Evaluator(metric)
    return await evaluator.evaluate_invocations(
        actual_invocations=normalized,
        expected_invocations=expected_invocations,
        conversation_scenario=conversation_scenario,
    )
