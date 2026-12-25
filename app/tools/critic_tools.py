"""Loop-exit tool used by the self-evaluation ``look_critic_agent``."""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext

from app.tools.errors import guided_error


def approve_curated_outfit_and_exit(
    verdict: str = "approved",
    notes: str = "All grounding, budget, stock, harmony, and policy checks passed.",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Approve the current outfit draft and exit the curation refinement loop.

    Called exclusively by ``look_critic_agent`` once all five self-evaluation
    checks (grounding, arithmetic/budget, stock/sizing, occasion/palette harmony,
    and policy/privacy) pass. Sets ``tool_context.actions.escalate = True`` so
    the enclosing ADK ``LoopAgent`` terminates immediately without a second pass.

    Args:
        verdict: Either ``"approved"`` (no caveats) or ``"approved_with_notes"``
            (e.g., client's budget is below the cheapest possible 2-piece pair).
        notes: Concise summary of the verification outcome and any minor caveats.
        tool_context: Injected ADK execution context (do not pass manually).

    Returns:
        A structured confirmation dict with ``status="approved"`` and ``verdict``,
        or a ``ToolErrorResponse`` if ``verdict`` is invalid.
    """
    normalized = verdict.strip().lower()
    if normalized not in ("approved", "approved_with_notes"):
        return guided_error(
            error_code="INVALID_CRITIC_VERDICT",
            message=f"Unsupported verdict '{verdict}'.",
            recovery_instruction=(
                "Use 'approved' or 'approved_with_notes' to exit the loop, or do "
                "not call this tool and reply with 'REVISE:' to request changes."
            ),
            retryable=True,
            valid_options=["approved", "approved_with_notes"],
        )

    if tool_context is not None:
        tool_context.actions.escalate = True
        tool_context.state["look_critique"] = f"{normalized.upper()}: {notes.strip()}"

    return {
        "status": "approved",
        "verdict": normalized,
        "notes": notes.strip(),
        "message": "Outfit draft passed self-evaluation; exiting refinement loop.",
    }
