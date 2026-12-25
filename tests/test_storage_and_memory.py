"""Tests for SQLite persistence, vector search, compaction, and async memory worker."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

from google.adk.events.event import Event
from google.genai import types

from app.config import Settings
from app.memory.compaction import (
    TranscriptionAwareEventSummarizer,
    build_compaction_config,
    build_context_cache_config,
    build_live_compression_config,
)
from app.memory.worker import MemoryConsolidationJob, MemoryConsolidationWorker
from app.models.schemas import BagItem, ExtractedPreferenceItem, MemoryEntry
from app.observability.pii import PiiRedactor
from app.storage.base import recompute_bag, seed_store_if_empty, utc_now_iso
from app.storage.embeddings import EmbeddingProvider
from app.storage.sqlite_store import SqliteAtelierStore


async def test_sqlite_persistence_across_reopen_and_vector_search(
    test_settings: Settings,
) -> None:
    embedder = EmbeddingProvider(test_settings)
    store1 = SqliteAtelierStore(db_path=test_settings.sqlite_db_path, embedder=embedder)
    await store1.initialize()
    seeded = await seed_store_if_empty(store1, embedder)
    assert seeded == 10
    # Idempotent when already seeded.
    assert await seed_store_if_empty(store1, embedder) == 0

    bag = recompute_bag(
        "client-persist",
        [
            BagItem(
                product_id="blazer-01",
                name="Sartoria Unstructured Cashmere Blazer",
                color="Midnight Navy",
                image="/frontend/assets/product_navy_blazer.jpg",
                size="L",
                unit_price_usd=1280,
                quantity=1,
                line_total_usd=1280,
            )
        ],
    )
    await store1.save_bag(bag)
    await store1.add_memory(
        MemoryEntry(
            memory_id="mem-1",
            client_id="client-persist",
            content="Prefers breathable linen in summer.",
            category="style",
            redaction_method="regex",
            created_at=utc_now_iso(),
        )
    )
    await store1.close()

    # Reopen from disk and confirm durability + vector ranking.
    store2 = SqliteAtelierStore(db_path=test_settings.sqlite_db_path, embedder=embedder)
    await store2.initialize()
    try:
        reloaded_bag = await store2.get_bag("client-persist")
        assert reloaded_bag.total_usd == 1280
        memories = await store2.list_memories("client-persist")
        assert len(memories) == 1
        assert "linen" in memories[0].content

        matches, backend = await store2.search_garments(
            "black tie tuxedo dinner jacket gala", limit=3
        )
        assert "sqlite" in backend
        assert matches[0].id == "tuxedo-08"

        footwear_44, _ = await store2.search_garments(
            "shoes", category="footwear", in_stock_size="44", limit=5
        )
        assert [m.id for m in footwear_44] == ["boot-09"]

        under_350, _ = await store2.search_garments("", max_price_usd=350, limit=10)
        assert {m.id for m in under_350} == {"shirt-07", "accessory-10"}
    finally:
        await store2.close()


def test_transcription_aware_summarizer_and_cache_configs(
    test_settings: Settings,
) -> None:
    compaction = build_compaction_config(test_settings)
    assert isinstance(compaction.summarizer, TranscriptionAwareEventSummarizer)
    assert compaction.compaction_interval == test_settings.compaction_interval

    events = [
        Event(
            author="user",
            input_transcription=types.Transcription(
                text="partial ignored", finished=False
            ),
        ),
        Event(
            author="user",
            input_transcription=types.Transcription(
                text="I wear size L and my email is user@example.com", finished=True
            ),
        ),
        Event(
            author="stylist_coordinator",
            output_transcription=types.Transcription(
                text="Wonderful, let me check blazer-01 for you.", finished=True
            ),
        ),
        Event(
            author="stylist_coordinator",
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        function_call=types.FunctionCall(
                            name="inspect_garment_specifications",
                            args={"product_id": "blazer-01"},
                        )
                    )
                ],
            ),
        ),
        Event(
            author="user",
            content=types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            name="inspect_garment_specifications",
                            response={
                                "status": "success",
                                "message": "Displayed blazer-01; call 555-012-3456",
                            },
                        )
                    )
                ],
            ),
        ),
    ]

    formatted = compaction.summarizer._format_events_for_prompt(events)
    assert "partial ignored" not in formatted
    assert "user [spoken]: I wear size L" in formatted
    assert "stylist_coordinator [spoken]: Wonderful" in formatted
    assert "user@example.com" not in formatted
    assert "[REDACTED_EMAIL]" in formatted
    assert "555-012-3456" not in formatted
    assert "[REDACTED_PHONE]" in formatted
    assert "[tool_call:inspect_garment_specifications]" in formatted
    assert "[tool_result:inspect_garment_specifications]" in formatted

    live_comp = build_live_compression_config(test_settings)
    assert live_comp.trigger_tokens == test_settings.live_compression_trigger_tokens
    assert live_comp.sliding_window is not None
    assert (
        live_comp.sliding_window.target_tokens
        == test_settings.live_compression_target_tokens
    )

    # Gemini 3.x non-live supports explicit context cache; Gemini 4 and Live do not.
    cache_3 = build_context_cache_config("gemini-3.5-flash")
    assert cache_3 is not None
    assert cache_3.min_tokens == 4096
    assert build_context_cache_config("gemini-4-hydrogen") is None
    assert build_context_cache_config("gemini-4-neon") is None
    assert build_context_cache_config("gemini-3.8-live") is None
    assert build_context_cache_config("gemini-embedding-001") is None


async def test_memory_worker_non_blocking_pii_scrub_and_memory_bank_sync(
    test_settings: Settings,
) -> None:
    embedder = EmbeddingProvider(test_settings)
    store = SqliteAtelierStore(db_path=test_settings.sqlite_db_path, embedder=embedder)
    await store.initialize()

    seen_excerpts: list[str] = []

    async def slow_extractor(redacted_excerpt: str) -> list[ExtractedPreferenceItem]:
        seen_excerpts.append(redacted_excerpt)
        await asyncio.sleep(0.08)
        return [
            ExtractedPreferenceItem(
                content="Wears size L in tailored blazers.", category="sizing"
            ),
            # Should be dropped because it still contains a redaction marker.
            ExtractedPreferenceItem(
                content="Reachable at [REDACTED_EMAIL].", category="general"
            ),
            # Should also be dropped after defense-in-depth scrub turns email into marker.
            ExtractedPreferenceItem(
                content="Email is leaked@example.com.", category="general"
            ),
        ]

    mock_memory_bank = AsyncMock()
    worker = MemoryConsolidationWorker(
        settings=test_settings,
        store=store,
        pii_redactor=PiiRedactor(dlp_enabled=False, project_id=""),
        memory_service=mock_memory_bank,
        memory_backend="vertex_ai_memory_bank",
        extractor=slow_extractor,
    )
    worker.start()
    try:
        t0 = time.perf_counter()
        accepted = worker.enqueue(
            MemoryConsolidationJob(
                client_id="client-mem",
                session_id="sess-1",
                user_text=(
                    "I wear size L in blazers. Email me at private@example.com "
                    "or call 555-019-8877."
                ),
                assistant_text="Noted, I will keep size L in mind.",
                source="text",
            )
        )
        enqueue_ms = (time.perf_counter() - t0) * 1000
        assert accepted is True
        assert enqueue_ms < 25.0, f"enqueue blocked for {enqueue_ms:.1f} ms"

        # Very short messages are skipped.
        assert (
            worker.enqueue(
                MemoryConsolidationJob(
                    client_id="client-mem", session_id="sess-1", user_text="hi"
                )
            )
            is False
        )

        await worker.drain(timeout_seconds=5.0)
        assert worker.processed_count == 1
        assert worker.stored_count == 1

        # Extractor never saw raw PII.
        assert "private@example.com" not in seen_excerpts[0]
        assert "555-019-8877" not in seen_excerpts[0]
        assert "[REDACTED_EMAIL]" in seen_excerpts[0]

        saved = await store.list_memories("client-mem")
        assert [m.content for m in saved] == ["Wears size L in tailored blazers."]

        # Memory Bank received ONLY the redacted, distilled preference.
        mock_memory_bank.add_session_to_memory.assert_awaited_once()
        synced_session = mock_memory_bank.add_session_to_memory.await_args.args[0]
        synced_text = synced_session.events[0].content.parts[0].text
        assert "Wears size L in tailored blazers." in synced_text
        assert "private@example.com" not in synced_text
        assert "leaked@example.com" not in synced_text
        assert "555-019-8877" not in synced_text
    finally:
        await worker.stop()
        await store.close()
