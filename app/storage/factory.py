"""Factories for the persistent store and ADK Session / Memory services."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from google.adk.memory import BaseMemoryService, VertexAiMemoryBankService
from google.adk.memory.base_memory_service import SearchMemoryResponse
from google.adk.memory.memory_entry import MemoryEntry as AdkMemoryEntry
from google.adk.sessions import (
    BaseSessionService,
    DatabaseSessionService,
    VertexAiSessionService,
)
from google.adk.sessions.session import Session
from google.genai import types

from app.config import Settings
from app.models.schemas import MemoryEntry
from app.observability.logging import get_logger
from app.observability.pii import redact_text
from app.storage.base import AtelierStore, utc_now_iso
from app.storage.embeddings import EmbeddingProvider
from app.storage.firestore_store import FirestoreAtelierStore
from app.storage.sqlite_store import SqliteAtelierStore

logger = get_logger("atelier_verve.storage.factory")


def _extract_agent_engine_id(raw: str) -> str:
    cleaned = raw.strip()
    if "/" in cleaned:
        return cleaned.rstrip("/").rsplit("/", 1)[-1]
    return cleaned


def resolve_agent_engine_id(settings: Settings) -> str:
    """Returns the configured Agent Engine ID, or discovers/creates one by display name."""
    if settings.agent_engine_id.strip():
        return _extract_agent_engine_id(settings.agent_engine_id)

    import agentplatform

    client = agentplatform.Client(
        project=settings.resolved_project_id or None,
        location=settings.agent_engine_location,
    )
    name = settings.agent_engine_display_name
    existing = list(client.runtimes.list(config={"filter": f'display_name="{name}"'}))
    runtime = (
        existing[0]
        if existing
        else client.runtimes.create(config={"display_name": name})
    )
    resolved = _extract_agent_engine_id(runtime.api_resource.name)
    logger.info(
        "agent_engine.resolved",
        display_name=name,
        agent_engine_id=resolved,
        location=settings.agent_engine_location,
    )
    return resolved


class PersistentStoreMemoryService(BaseMemoryService):
    """ADK ``BaseMemoryService`` backed by the persistent :class:`AtelierStore`.

    Used as the durable local fallback (SQLite or Firestore) when Vertex AI
    Agent Engine Memory Bank is not configured. Scrubs PII before every write.
    """

    def __init__(self, store: AtelierStore) -> None:
        self._store = store

    async def add_session_to_memory(self, session: Session) -> None:
        for event in session.events:
            if not event.content or not event.content.parts:
                continue
            if event.author not in ("user", "memory_consolidator"):
                continue
            texts = [
                part.text.strip()
                for part in event.content.parts
                if part.text and part.text.strip()
            ]
            if not texts:
                continue
            scrubbed = redact_text(" ".join(texts))[:240]
            await self._store.add_memory(
                MemoryEntry(
                    memory_id=f"mem-{uuid.uuid4().hex[:12]}",
                    client_id=session.user_id,
                    content=scrubbed,
                    category="general",
                    redaction_method="regex",
                    created_at=utc_now_iso(),
                )
            )

    async def search_memory(
        self, *, app_name: str, user_id: str, query: str
    ) -> SearchMemoryResponse:
        del app_name
        entries = await self._store.list_memories(user_id, query=query, limit=10)
        adk_entries = [
            AdkMemoryEntry(
                content=types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=entry.content)],
                ),
                author="user",
                timestamp=entry.created_at,
                custom_metadata={
                    "category": entry.category,
                    "redaction_method": entry.redaction_method,
                },
            )
            for entry in entries
        ]
        return SearchMemoryResponse(memories=adk_entries)


def build_store(settings: Settings, embedder: EmbeddingProvider) -> AtelierStore:
    """Creates the configured persistent :class:`AtelierStore`."""
    if settings.storage_backend == "firestore":
        logger.info(
            "storage.selected",
            backend="firestore",
            database=settings.firestore_database,
        )
        return FirestoreAtelierStore(
            project_id=settings.resolved_project_id,
            database=settings.firestore_database,
            embedder=embedder,
        )
    logger.info("storage.selected", backend="sqlite", db_path=settings.sqlite_db_path)
    return SqliteAtelierStore(db_path=settings.sqlite_db_path, embedder=embedder)


def build_session_service(
    settings: Settings,
    *,
    agent_engine_id: str | None = None,
) -> BaseSessionService:
    """Creates ``VertexAiSessionService`` (GCP) or ``DatabaseSessionService`` (SQL)."""
    if settings.session_backend == "agent_engine":
        engine_id = agent_engine_id or resolve_agent_engine_id(settings)
        logger.info(
            "session_service.selected",
            backend="vertex_ai_agent_engine",
            location=settings.agent_engine_location,
            agent_engine_id=engine_id,
        )
        return VertexAiSessionService(
            project=settings.resolved_project_id or None,
            location=settings.agent_engine_location,
            agent_engine_id=engine_id,
        )

    db_url = settings.database_url
    if db_url.startswith("sqlite+aiosqlite:///") and ":memory:" not in db_url:
        raw_path = db_url.removeprefix("sqlite+aiosqlite:///")
        if raw_path:
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
    logger.info(
        "session_service.selected",
        backend="database",
        dialect=db_url.split(":", 1)[0],
    )
    return DatabaseSessionService(db_url=db_url)


def build_memory_service(
    settings: Settings,
    store: AtelierStore,
    *,
    agent_engine_id: str | None = None,
) -> tuple[BaseMemoryService, str]:
    """Creates ``VertexAiMemoryBankService`` (GCP) or persistent store memory."""
    if settings.memory_backend == "memory_bank":
        engine_id = agent_engine_id or resolve_agent_engine_id(settings)
        logger.info(
            "memory_service.selected",
            backend="vertex_ai_memory_bank",
            location=settings.agent_engine_location,
            agent_engine_id=engine_id,
        )
        service: Any = VertexAiMemoryBankService(
            project=settings.resolved_project_id or None,
            location=settings.agent_engine_location,
            agent_engine_id=engine_id,
        )
        return service, "vertex_ai_memory_bank"

    logger.info("memory_service.selected", backend=f"persistent_{store.backend_name}")
    return PersistentStoreMemoryService(store), f"persistent_{store.backend_name}"
