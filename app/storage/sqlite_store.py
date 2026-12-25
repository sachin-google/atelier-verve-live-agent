"""Async SQLite persistence & vector-search store for local development and tests."""

from __future__ import annotations

import json
from pathlib import Path

import aiosqlite

from app.data.catalog import build_garment_embedding_text
from app.models.schemas import (
    Garment,
    GarmentSummary,
    MemoryEntry,
    OrderRecord,
    PendingApprovalRecord,
    ShoppingBag,
)
from app.observability.tracing import get_tracer, set_redacted_attributes
from app.storage.base import (
    AtelierStore,
    matches_garment_filters,
    recompute_bag,
    to_garment_summary,
)
from app.storage.embeddings import (
    EmbeddingProvider,
    cosine_similarity,
    local_hash_embedding,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS catalog (
    id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    embedding_json TEXT NOT NULL,
    embedding_source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bags (
    client_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_client ON orders(client_id, created_at DESC);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approvals_client ON approvals(client_id, status);
CREATE TABLE IF NOT EXISTS memories (
    memory_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    normalized_content TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(client_id, normalized_content)
);
CREATE INDEX IF NOT EXISTS idx_memories_client ON memories(client_id, created_at DESC);
"""


class SqliteAtelierStore(AtelierStore):
    """Durable SQLite-backed :class:`AtelierStore` with cosine vector search."""

    backend_name = "sqlite"

    def __init__(self, db_path: str, embedder: EmbeddingProvider) -> None:
        self.db_path = db_path
        self.embedder = embedder
        self._conn: aiosqlite.Connection | None = None

    async def initialize(self) -> None:
        if self._conn is not None:
            return
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.executescript(_SCHEMA_SQL)
        await self._conn.commit()

    async def _db(self) -> aiosqlite.Connection:
        if self._conn is None:
            await self.initialize()
        assert self._conn is not None
        return self._conn

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def upsert_catalog_item(
        self, garment: Garment, embedding: list[float], embedding_source: str
    ) -> None:
        db = await self._db()
        await db.execute(
            """
            INSERT INTO catalog (id, payload_json, embedding_json, embedding_source)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                payload_json = excluded.payload_json,
                embedding_json = excluded.embedding_json,
                embedding_source = excluded.embedding_source
            """,
            (
                garment.id,
                garment.model_dump_json(),
                json.dumps(embedding),
                embedding_source,
            ),
        )
        await db.commit()

    async def list_garments(self) -> list[Garment]:
        db = await self._db()
        async with db.execute("SELECT payload_json FROM catalog ORDER BY id") as cur:
            rows = await cur.fetchall()
        return [Garment.model_validate_json(row["payload_json"]) for row in rows]

    async def get_garment(self, product_id: str) -> Garment | None:
        db = await self._db()
        async with db.execute(
            "SELECT payload_json FROM catalog WHERE id = ?", (product_id,)
        ) as cur:
            row = await cur.fetchone()
        return Garment.model_validate_json(row["payload_json"]) if row else None

    async def search_garments(
        self,
        query: str,
        *,
        category: str = "all",
        max_price_usd: int | None = None,
        season: str | None = None,
        in_stock_size: str | None = None,
        limit: int = 6,
    ) -> tuple[list[GarmentSummary], str]:
        tracer = get_tracer("atelier_verve.storage")
        with tracer.start_as_current_span("sqlite.catalog.search") as span:
            set_redacted_attributes(
                span,
                {
                    "db.system": "sqlite",
                    "catalog.category": category,
                    "catalog.has_query": bool(query.strip()),
                    "catalog.max_price_usd": max_price_usd,
                },
            )
            db = await self._db()
            async with db.execute(
                "SELECT payload_json, embedding_json, embedding_source FROM catalog ORDER BY id"
            ) as cur:
                rows = await cur.fetchall()

            cleaned_query = query.strip()
            query_vec: list[float] | None = None
            query_source = "none"
            if cleaned_query:
                query_vec, query_source = await self.embedder.embed_text(cleaned_query)

            scored: list[tuple[float, Garment]] = []
            for row in rows:
                garment = Garment.model_validate_json(row["payload_json"])
                if not matches_garment_filters(
                    garment,
                    category=category,
                    max_price_usd=max_price_usd,
                    season=season,
                    in_stock_size=in_stock_size,
                ):
                    continue
                if query_vec is None:
                    score = 1.0
                elif row["embedding_source"] == query_source:
                    doc_vec = json.loads(row["embedding_json"])
                    score = cosine_similarity(query_vec, doc_vec)
                else:
                    # Keep vector spaces aligned if embedding backend changed.
                    local_q = local_hash_embedding(
                        cleaned_query, self.embedder.dimension
                    )
                    local_d = local_hash_embedding(
                        build_garment_embedding_text(garment.model_dump()),
                        self.embedder.dimension,
                    )
                    score = cosine_similarity(local_q, local_d)
                scored.append((score, garment))

            if cleaned_query:
                scored.sort(key=lambda pair: (-pair[0], pair[1].id))
                # For local hashed vectors, exclude completely unrelated 0-score items
                # when at least one item matched semantically.
                if query_source == "local":
                    positive = [pair for pair in scored if pair[0] > 0.0]
                    if positive:
                        scored = positive
            else:
                scored.sort(key=lambda pair: pair[1].id)

            results = [
                to_garment_summary(garment, score) for score, garment in scored[:limit]
            ]
            backend_label = f"sqlite_vector:{query_source}"
            span.set_attribute("catalog.matched_count", len(results))
            return results, backend_label

    async def get_bag(self, client_id: str) -> ShoppingBag:
        db = await self._db()
        async with db.execute(
            "SELECT payload_json FROM bags WHERE client_id = ?", (client_id,)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return recompute_bag(client_id, [])
        return ShoppingBag.model_validate_json(row["payload_json"])

    async def save_bag(self, bag: ShoppingBag) -> ShoppingBag:
        db = await self._db()
        await db.execute(
            """
            INSERT INTO bags (client_id, payload_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(client_id) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (bag.client_id, bag.model_dump_json(), bag.updated_at),
        )
        await db.commit()
        return bag

    async def create_order(self, order: OrderRecord) -> OrderRecord:
        db = await self._db()
        await db.execute(
            """
            INSERT INTO orders (order_id, client_id, payload_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                order.order_id,
                order.client_id,
                order.model_dump_json(),
                order.created_at,
            ),
        )
        await db.commit()
        return order

    async def list_orders(self, client_id: str, limit: int = 20) -> list[OrderRecord]:
        db = await self._db()
        async with db.execute(
            """
            SELECT payload_json FROM orders
            WHERE client_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (client_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [OrderRecord.model_validate_json(row["payload_json"]) for row in rows]

    async def create_approval(
        self, record: PendingApprovalRecord
    ) -> PendingApprovalRecord:
        db = await self._db()
        await db.execute(
            """
            INSERT INTO approvals (approval_id, client_id, status, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                record.approval_id,
                record.client_id,
                record.status,
                record.model_dump_json(),
                record.created_at,
            ),
        )
        await db.commit()
        return record

    async def get_approval(self, approval_id: str) -> PendingApprovalRecord | None:
        db = await self._db()
        async with db.execute(
            "SELECT payload_json FROM approvals WHERE approval_id = ?", (approval_id,)
        ) as cur:
            row = await cur.fetchone()
        return (
            PendingApprovalRecord.model_validate_json(row["payload_json"])
            if row
            else None
        )

    async def list_pending_approvals(
        self, client_id: str
    ) -> list[PendingApprovalRecord]:
        db = await self._db()
        async with db.execute(
            """
            SELECT payload_json FROM approvals
            WHERE client_id = ? AND status = 'pending'
            ORDER BY created_at DESC
            """,
            (client_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            PendingApprovalRecord.model_validate_json(row["payload_json"])
            for row in rows
        ]

    async def update_approval(
        self, record: PendingApprovalRecord
    ) -> PendingApprovalRecord:
        db = await self._db()
        await db.execute(
            """
            UPDATE approvals
            SET status = ?, payload_json = ?
            WHERE approval_id = ?
            """,
            (record.status, record.model_dump_json(), record.approval_id),
        )
        await db.commit()
        return record

    async def add_memory(self, entry: MemoryEntry) -> MemoryEntry:
        db = await self._db()
        normalized = " ".join(entry.content.lower().split())
        await db.execute(
            """
            INSERT INTO memories (memory_id, client_id, normalized_content, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(client_id, normalized_content) DO UPDATE SET
                payload_json = excluded.payload_json,
                created_at = excluded.created_at
            """,
            (
                entry.memory_id,
                entry.client_id,
                normalized,
                entry.model_dump_json(),
                entry.created_at,
            ),
        )
        await db.commit()
        return entry

    async def list_memories(
        self, client_id: str, *, query: str = "", limit: int = 10
    ) -> list[MemoryEntry]:
        db = await self._db()
        async with db.execute(
            """
            SELECT payload_json FROM memories
            WHERE client_id = ?
            ORDER BY created_at DESC
            LIMIT 50
            """,
            (client_id,),
        ) as cur:
            rows = await cur.fetchall()
        entries = [MemoryEntry.model_validate_json(row["payload_json"]) for row in rows]
        if query.strip() and len(entries) > 1:
            q_vec = local_hash_embedding(query, 256)
            entries.sort(
                key=lambda e: (
                    -cosine_similarity(q_vec, local_hash_embedding(e.content, 256)),
                    e.created_at,
                )
            )
        return entries[:limit]
