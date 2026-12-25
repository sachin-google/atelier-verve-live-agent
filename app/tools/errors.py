"""Guided error-response builders for LLM-recoverable tool failures."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.models.schemas import ToolErrorResponse


def guided_error(
    *,
    error_code: str,
    message: str,
    recovery_instruction: str,
    retryable: bool = True,
    valid_options: list[str] | None = None,
) -> dict[str, Any]:
    """Returns a validated :class:`ToolErrorResponse` dictionary for the LLM."""
    return ToolErrorResponse(
        error_code=error_code,
        retryable=retryable,
        message=message,
        recovery_instruction=recovery_instruction,
        valid_options=valid_options or [],
    ).model_dump(mode="json")


def validation_guided_error(
    exc: ValidationError,
    *,
    tool_name: str,
    valid_options: list[str] | None = None,
) -> dict[str, Any]:
    """Converts a Pydantic ``ValidationError`` into an actionable LLM error dict."""
    issues = []
    for err in exc.errors()[:4]:
        loc = ".".join(str(part) for part in err.get("loc", ())) or "input"
        issues.append(f"{loc}: {err.get('msg', 'invalid value')}")
    detail = "; ".join(issues)
    return guided_error(
        error_code="INVALID_TOOL_ARGUMENTS",
        message=f"Arguments for '{tool_name}' failed schema validation ({detail}).",
        recovery_instruction=(
            f"Correct the invalid field(s) ({detail}) and retry '{tool_name}' once, "
            "or ask the client to clarify the missing/invalid value."
        ),
        retryable=True,
        valid_options=valid_options,
    )
