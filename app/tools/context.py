"""Runtime dependency container, request-scoped ContextVars, and UI event bus.

Allows tools to execute identically under FastAPI (``/ws/live`` and
``/api/chat``), ``adk web``, ``adk run``, ``adk eval``, and ``pytest`` without
coupling tool signatures to HTTP or WebSocket objects.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

from google.adk.memory import BaseMemoryService

from app.config import Settings, get_settings
from app.memory.worker import MemoryConsolidationWorker
from app.observability.pii import PiiRedactor, redact_object
from app.storage.base import AtelierStore, seed_store_if_empty
from app.storage.embeddings import EmbeddingProvider
from app.storage.factory import build_memory_service, build_store

ExecutionMode = Literal["text", "live"]

_client_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "atelier_client_id", default=None
)
_session_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "atelier_session_id", default=None
)
_execution_mode_var: contextvars.ContextVar[ExecutionMode] = contextvars.ContextVar(
    "atelier_execution_mode", default="text"
)
_ui_collector_var: contextvars.ContextVar[list[dict[str, Any]] | None] = (
    contextvars.ContextVar("atelier_ui_collector", default=None)
)


class UiEventBus:
    """In-process pub/sub delivering real-time showroom UI events to live WebSockets."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(
            set
        )
        self._live_notifiers: dict[str, Any] = {}

    def subscribe(self, session_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=128)
        self._subscribers[session_id].add(queue)
        return queue

    def unsubscribe(
        self, session_id: str, queue: asyncio.Queue[dict[str, Any]]
    ) -> None:
        subs = self._subscribers.get(session_id)
        if subs is not None:
            subs.discard(queue)
            if not subs:
                self._subscribers.pop(session_id, None)

    def publish(self, session_id: str, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(session_id, ())):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    def register_live_queue(self, session_id: str, live_request_queue: Any) -> None:
        self._live_notifiers[session_id] = live_request_queue

    def unregister_live_queue(self, session_id: str) -> None:
        self._live_notifiers.pop(session_id, None)

    def get_live_queue(self, session_id: str) -> Any | None:
        return self._live_notifiers.get(session_id)


@dataclass
class RuntimeContainer:
    """Shared application services injected into tools and FastAPI endpoints."""

    settings: Settings
    store: AtelierStore
    embedder: EmbeddingProvider
    pii_redactor: PiiRedactor
    memory_service: BaseMemoryService
    memory_backend: str
    memory_worker: MemoryConsolidationWorker | None = None
    ui_bus: UiEventBus = field(default_factory=UiEventBus)
    agent_engine_id: str | None = None


_RUNTIME: RuntimeContainer | None = None
_RUNTIME_LOCK = asyncio.Lock()


def set_runtime(container: RuntimeContainer | None) -> None:
    """Installs (or clears) the active process-wide :class:`RuntimeContainer`."""
    global _RUNTIME
    _RUNTIME = container


def peek_runtime() -> RuntimeContainer | None:
    """Returns the active runtime without triggering lazy initialization."""
    return _RUNTIME


async def get_runtime() -> RuntimeContainer:
    """Returns the active runtime, lazily initializing for ``adk web`` / ``adk eval``."""
    global _RUNTIME
    if _RUNTIME is not None:
        return _RUNTIME
    async with _RUNTIME_LOCK:
        if _RUNTIME is not None:
            return _RUNTIME
        settings = get_settings()
        embedder = EmbeddingProvider(settings)
        store = build_store(settings, embedder)
        await store.initialize()
        await seed_store_if_empty(store, embedder)
        memory_service, memory_backend = build_memory_service(settings, store)
        pii_redactor = PiiRedactor(
            dlp_enabled=settings.dlp_enabled,
            project_id=settings.resolved_project_id,
        )
        _RUNTIME = RuntimeContainer(
            settings=settings,
            store=store,
            embedder=embedder,
            pii_redactor=pii_redactor,
            memory_service=memory_service,
            memory_backend=memory_backend,
        )
        return _RUNTIME


@contextlib.contextmanager
def bind_request_context(
    *,
    client_id: str,
    session_id: str,
    mode: ExecutionMode = "text",
    ui_collector: list[dict[str, Any]] | None = None,
) -> Iterator[None]:
    """Binds per-request client, session, execution mode, and UI collector."""
    t_client = _client_id_var.set(client_id)
    t_session = _session_id_var.set(session_id)
    t_mode = _execution_mode_var.set(mode)
    t_ui = _ui_collector_var.set(ui_collector)
    try:
        yield
    finally:
        _client_id_var.reset(t_client)
        _session_id_var.reset(t_session)
        _execution_mode_var.reset(t_mode)
        _ui_collector_var.reset(t_ui)


def resolve_client_id(tool_context: Any | None = None) -> str:
    """Resolves the active client handle from ContextVar or ADK ``ToolContext``."""
    ctx_val = _client_id_var.get()
    if ctx_val:
        return ctx_val
    if tool_context is not None:
        state = getattr(tool_context, "state", None)
        if state is not None and state.get("client_id"):
            return str(state["client_id"])
        user_id = getattr(tool_context, "user_id", None)
        if user_id:
            return str(user_id)
    return "guest-default"


def resolve_session_id(tool_context: Any | None = None) -> str:
    """Resolves the active session ID from ContextVar or ADK ``ToolContext``."""
    ctx_val = _session_id_var.get()
    if ctx_val:
        return ctx_val
    if tool_context is not None:
        session = getattr(tool_context, "session", None)
        if session is not None and getattr(session, "id", None):
            return str(session.id)
        state = getattr(tool_context, "state", None)
        if state is not None and state.get("session_id"):
            return str(state["session_id"])
    return "session-default"


def get_execution_mode() -> ExecutionMode:
    """Returns ``'live'`` inside ``/ws/live`` or ``'text'`` otherwise."""
    return _execution_mode_var.get()


def emit_ui_event(
    event_type: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
) -> None:
    """Dispatches a PII-scrubbed UI synchronization event to REST and/or live WS."""
    envelope = {"type": "ui_event", "event": event_type, "data": redact_object(payload)}
    collector = _ui_collector_var.get()
    if collector is not None:
        collector.append(envelope)
    sid = session_id or _session_id_var.get()
    runtime = _RUNTIME
    if sid and runtime is not None:
        runtime.ui_bus.publish(sid, envelope)
