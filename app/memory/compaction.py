"""History compaction, live context-window compression, and conditional caching.

Combines three complementary mechanisms:
1. ``EventsCompactionConfig`` with :class:`TranscriptionAwareEventSummarizer`
   (routed to ``LIGHTWEIGHT`` / ``gemini-3.5-flash-lite``). Unlike ADK's default
   ``LlmEventSummarizer``, this subclass also includes live spoken
   ``input_transcription`` / ``output_transcription`` events (which have no
   ``event.content``) and scrubs PII before summarization.
2. ``types.ContextWindowCompressionConfig`` (sliding window) for
   ``Runner.run_live()`` sessions on ``gemini-3.8-live``, preventing the 2-minute
   audio-video / 15-minute audio-only limit.
3. Conditional ``ContextCacheConfig`` when a Gemini 3.x non-live model is
   configured (Gemini 4 models do not use explicit ``ContextCacheConfig``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.events.event import Event
from google.genai import types

from app.config import Settings, get_settings
from app.models.router import (
    ModelTier,
    build_gemini_model,
    supports_explicit_context_cache,
)
from app.observability.pii import redact_object, redact_text
from app.prompts.constitutions import COMPACTION_SUMMARIZER_PROMPT


class TranscriptionAwareEventSummarizer(LlmEventSummarizer):
    """ADK ``LlmEventSummarizer`` that preserves spoken live turns and scrubs PII."""

    def _format_events_for_prompt(self, events: Sequence[Event]) -> str:
        lines: list[str] = []
        for event in events:
            author = getattr(event, "author", None) or "unknown"

            # 1. Standard text / tool-call / tool-response parts.
            content = getattr(event, "content", None)
            if content and getattr(content, "parts", None):
                for part in content.parts:
                    if getattr(part, "thought", False):
                        continue
                    text = getattr(part, "text", None)
                    if text and text.strip():
                        lines.append(f"{author}: {redact_text(text.strip())}")
                    fc = getattr(part, "function_call", None)
                    if fc is not None:
                        safe_args = redact_object(getattr(fc, "args", {}) or {})
                        lines.append(f"{author} [tool_call:{fc.name}]: {safe_args}")
                    fr = getattr(part, "function_response", None)
                    if fr is not None:
                        resp: Any = getattr(fr, "response", {}) or {}
                        status = resp.get("status") if isinstance(resp, dict) else None
                        msg = resp.get("message") if isinstance(resp, dict) else None
                        summary = redact_object(
                            {"status": status, "message": msg}
                            if (status or msg)
                            else resp,
                            max_str_len=300,
                        )
                        lines.append(f"{author} [tool_result:{fr.name}]: {summary}")

            # 2. Live API spoken transcriptions (emitted without event.content).
            in_tr = getattr(event, "input_transcription", None)
            if in_tr is not None and getattr(in_tr, "text", None):
                if getattr(in_tr, "finished", True) is not False:
                    lines.append(f"user [spoken]: {redact_text(in_tr.text.strip())}")

            out_tr = getattr(event, "output_transcription", None)
            if out_tr is not None and getattr(out_tr, "text", None):
                if getattr(out_tr, "finished", True) is not False:
                    lines.append(
                        f"{author} [spoken]: {redact_text(out_tr.text.strip())}"
                    )

        return "\n".join(lines)


def build_compaction_config(
    settings: Settings | None = None,
) -> EventsCompactionConfig:
    """Builds ADK ``EventsCompactionConfig`` backed by the lightweight Gemini tier."""
    cfg = settings or get_settings()
    summarizer = TranscriptionAwareEventSummarizer(
        llm=build_gemini_model(ModelTier.LIGHTWEIGHT, cfg),
        prompt_template=COMPACTION_SUMMARIZER_PROMPT,
    )
    return EventsCompactionConfig(
        summarizer=summarizer,
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
        token_threshold=cfg.compaction_token_threshold,
        event_retention_size=cfg.compaction_event_retention_size,
    )


def build_live_compression_config(
    settings: Settings | None = None,
) -> types.ContextWindowCompressionConfig:
    """Builds the Gemini Live API server-side sliding-window compression config."""
    cfg = settings or get_settings()
    target = min(
        cfg.live_compression_target_tokens,
        cfg.live_compression_trigger_tokens,
    )
    return types.ContextWindowCompressionConfig(
        trigger_tokens=cfg.live_compression_trigger_tokens,
        sliding_window=types.SlidingWindow(target_tokens=target),
    )


def build_context_cache_config(model_id: str) -> ContextCacheConfig | None:
    """Returns ``ContextCacheConfig`` only for model families that support it."""
    if not supports_explicit_context_cache(model_id):
        return None
    return ContextCacheConfig(
        cache_intervals=10,
        ttl_seconds=1800,
        min_tokens=4096,
    )
