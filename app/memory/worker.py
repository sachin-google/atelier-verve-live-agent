"""Non-blocking asynchronous memory extraction and consolidation worker.

Runs expensive PII scrubbing (Cloud DLP), LLM preference extraction
(``gemini-3.5-flash-lite``), and persistence (Firestore/SQLite + optional
Vertex AI Agent Engine Memory Bank) in a dedicated background ``asyncio`` task
fed by a bounded queue so HTTP and Live Avatar WebSocket turns never block.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from google import genai
from google.adk.events.event import Event
from google.adk.memory import BaseMemoryService
from google.adk.sessions.session import Session
from google.genai import types

from app.config import APP_NAME, Settings
from app.models.router import ModelTier, build_client_kwargs
from app.models.schemas import (
    ExtractedPreferenceItem,
    ExtractedPreferences,
    MemoryEntry,
)
from app.observability.logging import get_logger
from app.observability.pii import PiiRedactor, redact_text
from app.observability.tracing import get_tracer, set_redacted_attributes
from app.prompts.constitutions import MEMORY_EXTRACTION_PROMPT
from app.storage.base import AtelierStore, utc_now_iso

logger = get_logger("atelier_verve.memory.worker")

PreferenceExtractor = Callable[[str], Awaitable[list[ExtractedPreferenceItem]]]

_REDACTION_MARKER_RE = re.compile(
    r"\[(?:REDACTED_[A-Z_]+|EMAIL_ADDRESS|PHONE_NUMBER|CREDIT_CARD_NUMBER|"
    r"US_SOCIAL_SECURITY_NUMBER|STREET_ADDRESS|PASSPORT|IBAN_CODE|IP_ADDRESS|DATE_OF_BIRTH)\]"
)

_SIZE_HINT_RE = re.compile(
    r"\b(?:wear|size|usually a|prefer size|i'm a|i am a)\s+"
    r"(?:EU\s*)?(XS|S|M|L|XL|30|32|34|36|41|42|43|44)\b",
    re.IGNORECASE,
)
_PREFER_HINT_RE = re.compile(
    r"\b(?:i\s+(?:prefer|love|like|favor|avoid|dislike|hate|always wear))\s+([^.!?;]{3,90})",
    re.IGNORECASE,
)
_BUDGET_HINT_RE = re.compile(
    r"\b(?:budget(?:\s+is|\s+of)?|under|below|up to|max(?:imum)?)\s+\$?(\d{1,2},?\d{3}|\d{3})\b",
    re.IGNORECASE,
)


def heuristic_extract_preferences(redacted_text: str) -> list[ExtractedPreferenceItem]:
    """Deterministic fallback extractor used when offline or if the LLM call fails."""
    items: list[ExtractedPreferenceItem] = []
    seen: set[str] = set()

    def _add(content: str, category: Any) -> None:
        cleaned = " ".join(content.strip().split())
        if len(cleaned) < 4 or _REDACTION_MARKER_RE.search(cleaned):
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            items.append(
                ExtractedPreferenceItem(content=cleaned[:240], category=category)
            )

    for match in _SIZE_HINT_RE.finditer(redacted_text):
        _add(f"Mentioned preferred size {match.group(1).upper()}.", "sizing")
    for match in _PREFER_HINT_RE.finditer(redacted_text):
        clause = match.group(0).strip()
        _add(clause[0].upper() + clause[1:] + ".", "style")
    for match in _BUDGET_HINT_RE.finditer(redacted_text):
        _add(f"Stated target budget around ${match.group(1)} USD.", "budget")
    return items


@dataclass(frozen=True)
class MemoryConsolidationJob:
    """Queued unit of conversation text to scrub, distill, and persist."""

    client_id: str
    session_id: str
    user_text: str
    assistant_text: str = ""
    source: str = "text"


class MemoryConsolidationWorker:
    """Background ``asyncio`` worker for non-blocking, PII-safe memory writes."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: AtelierStore,
        pii_redactor: PiiRedactor,
        memory_service: BaseMemoryService | None = None,
        memory_backend: str = "persistent_sqlite",
        extractor: PreferenceExtractor | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.pii_redactor = pii_redactor
        self.memory_service = memory_service
        self.memory_backend = memory_backend
        self._extractor = extractor
        self._queue: asyncio.Queue[MemoryConsolidationJob] = asyncio.Queue(
            maxsize=settings.memory_worker_queue_size
        )
        self._task: asyncio.Task[None] | None = None
        self._genai_client: Any | None = None
        self.processed_count = 0
        self.dropped_count = 0
        self.stored_count = 0

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        """Starts the background consumer task if enabled and not already running."""
        if not self.settings.memory_worker_enabled or self.is_running:
            return
        self._task = asyncio.create_task(
            self._run_loop(), name="atelier-memory-consolidation-worker"
        )
        logger.info(
            "memory_worker.started",
            queue_maxsize=self.settings.memory_worker_queue_size,
            memory_backend=self.memory_backend,
            dlp_enabled=self.pii_redactor.dlp_enabled,
        )

    def enqueue(self, job: MemoryConsolidationJob) -> bool:
        """Enqueues a job without blocking the caller. Returns False if skipped/full."""
        if not self.settings.memory_worker_enabled:
            return False
        if not job.user_text or len(job.user_text.strip()) < 6:
            return False
        if not self.is_running:
            self.start()
        try:
            self._queue.put_nowait(job)
            logger.info(
                "memory_worker.enqueued",
                client_id=job.client_id,
                session_id=job.session_id,
                source=job.source,
                queue_depth=self._queue.qsize(),
            )
            return True
        except asyncio.QueueFull:
            self.dropped_count += 1
            logger.warning(
                "memory_worker.queue_full",
                client_id=job.client_id,
                dropped_count=self.dropped_count,
            )
            return False

    async def drain(self, timeout_seconds: float = 10.0) -> None:
        """Waits for all currently queued jobs to finish processing."""
        if self._queue.empty() and not self.is_running:
            return
        await asyncio.wait_for(self._queue.join(), timeout=timeout_seconds)

    async def stop(self, timeout_seconds: float = 5.0) -> None:
        """Gracefully drains remaining jobs (up to timeout) and cancels the worker."""
        if self._task is None:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._queue.join(), timeout=timeout_seconds)
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        logger.info(
            "memory_worker.stopped",
            processed_count=self.processed_count,
            stored_count=self.stored_count,
            dropped_count=self.dropped_count,
        )

    async def _run_loop(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._process_job(job)
            except Exception as exc:
                logger.warning(
                    "memory_worker.job_failed",
                    client_id=job.client_id,
                    session_id=job.session_id,
                    error_type=type(exc).__name__,
                )
            finally:
                self.processed_count += 1
                self._queue.task_done()

    async def _extract_with_llm(
        self, redacted_excerpt: str
    ) -> list[ExtractedPreferenceItem]:
        if not self.settings.resolved_project_id:
            return heuristic_extract_preferences(redacted_excerpt)
        try:
            if self._genai_client is None:
                self._genai_client = genai.Client(
                    **build_client_kwargs(ModelTier.LIGHTWEIGHT, self.settings)
                )
            response = await asyncio.wait_for(
                self._genai_client.aio.models.generate_content(
                    model=self.settings.lightweight_model_id,
                    contents=f"Redacted excerpt:\n{redacted_excerpt}",
                    config=types.GenerateContentConfig(
                        system_instruction=MEMORY_EXTRACTION_PROMPT,
                        response_mime_type="application/json",
                        response_schema=ExtractedPreferences,
                        temperature=0.0,
                        max_output_tokens=512,
                    ),
                ),
                timeout=12.0,
            )
            if response.text:
                parsed = ExtractedPreferences.model_validate_json(response.text)
                return parsed.preferences
            return []
        except Exception as exc:
            logger.warning(
                "memory_worker.llm_extract_fallback",
                model=self.settings.lightweight_model_id,
                error_type=type(exc).__name__,
            )
            return heuristic_extract_preferences(redacted_excerpt)

    async def _process_job(self, job: MemoryConsolidationJob) -> None:
        started = time.perf_counter()
        tracer = get_tracer("atelier_verve.memory")
        with tracer.start_as_current_span("memory.consolidate") as span:
            set_redacted_attributes(
                span,
                {
                    "atelier.client_id": job.client_id,
                    "atelier.session_id": job.session_id,
                    "memory.source": job.source,
                    "memory.backend": self.memory_backend,
                },
            )
            raw_excerpt = f"Client: {job.user_text.strip()}"
            if job.assistant_text.strip():
                raw_excerpt += f"\nStylist: {job.assistant_text.strip()[:600]}"

            # Step 1: Scrub PII before calling the extractor or writing anywhere.
            with tracer.start_as_current_span("memory.pii_redact") as dlp_span:
                (
                    redacted_excerpt,
                    redaction_method,
                ) = await self.pii_redactor.redact_async(raw_excerpt)
                dlp_span.set_attribute("pii.method", redaction_method)

            # Step 2: Distill durable preferences.
            extractor = self._extractor or self._extract_with_llm
            with tracer.start_as_current_span("memory.extract_preferences"):
                candidates = await extractor(redacted_excerpt)

            # Step 3: Defense-in-depth scrub and persist to store.
            saved_texts: list[str] = []
            for item in candidates:
                clean = redact_text(item.content).strip()
                if len(clean) < 4 or _REDACTION_MARKER_RE.search(clean):
                    continue
                entry = MemoryEntry(
                    memory_id=f"mem-{uuid.uuid4().hex[:12]}",
                    client_id=job.client_id,
                    content=clean[:240],
                    category=item.category,
                    redaction_method=redaction_method,
                    created_at=utc_now_iso(),
                )
                await self.store.add_memory(entry)
                saved_texts.append(clean[:240])
                self.stored_count += 1

            # Step 4: Mirror ONLY the redacted, distilled preferences into
            # Vertex AI Agent Engine Memory Bank when configured.
            if (
                saved_texts
                and self.memory_service is not None
                and self.memory_backend == "vertex_ai_memory_bank"
            ):
                with tracer.start_as_current_span("memory.sync_memory_bank"):
                    try:
                        redacted_session = Session(
                            id=f"{job.session_id}-mem-{uuid.uuid4().hex[:6]}",
                            app_name=APP_NAME,
                            user_id=job.client_id,
                            events=[
                                Event(
                                    author="user",
                                    content=types.Content(
                                        role="user",
                                        parts=[
                                            types.Part.from_text(
                                                text="My style preferences: "
                                                + " ".join(saved_texts)
                                            )
                                        ],
                                    ),
                                )
                            ],
                        )
                        await asyncio.wait_for(
                            self.memory_service.add_session_to_memory(redacted_session),
                            timeout=20.0,
                        )
                    except Exception as exc:
                        logger.warning(
                            "memory_worker.memory_bank_sync_failed",
                            client_id=job.client_id,
                            error_type=type(exc).__name__,
                        )

            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            span.set_attribute("memory.saved_count", len(saved_texts))
            logger.info(
                "memory_worker.consolidated",
                client_id=job.client_id,
                session_id=job.session_id,
                redaction_method=redaction_method,
                saved_count=len(saved_texts),
                duration_ms=duration_ms,
            )
