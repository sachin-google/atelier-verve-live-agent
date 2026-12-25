"""Google Cloud Firestore Native store with 768-d vector similarity search.

Targets a dedicated Firestore database (default ``atelier-verve``) and uses
Firestore's native ``find_nearest`` cosine vector index on the ``catalog``
collection, alongside persistent ``bags``, ``orders``, ``approvals``, and
``memories`` collections.
"""

from __future__ import annotations

import hashlib
from typing import Any

from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google.cloud.firestore_v1.vector import Vector

from app.data.catalog import build_garment_embedding_text
from app.models.schemas import (
    Garment,
    GarmentSummary,
    MemoryEntry,
    OrderRecord,
    PendingApprovalRecord,
    ShoppingBag,
)
from app.observability.logging import get_logger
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

logger = get_logger("atelier_verve.firestore")


class FirestoreAtelierStore(AtelierStore):
    """Serverless Firestore-backed :class:`AtelierStore` with native vector search."""

    backend_name = "firestore"

    def __init__(
        self,
        *,
        project_id: str,
        database: str,
        embedder: EmbeddingProvider,
        client: Any | None = None,
    ) -> None:
        self.project_id = project_id or None
        self.database = database
        self.embedder = embedder
        self._client = client

    async def initialize(self) -> None:
        if self._client is None:
            self._client = firestore.AsyncClient(
                project=self.project_id,
                database=self.database,
            )

    async def _db(self) -> Any:
        if self._client is None:
            await self.initialize()
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            close_fn = getattr(self._client, "close", None)
            if callable(close_fn):
                close_fn()
            self._client = None

    async def upsert_catalog_item(
        self, garment: Garment, embedding: list[float], embedding_source: str
    ) -> None:
        db = await self._db()
        doc = {
            "garment": garment.model_dump(mode="json"),
            "category": garment.category,
            "price_usd": garment.price_usd,
            "embedding": Vector(embedding),
            "embedding_source": embedding_source,
        }
        await db.collection("catalog").document(garment.id).set(doc)

    async def list_garments(self) -> list[Garment]:
        db = await self._db()
        garments: list[Garment] = []
        async for snap in db.collection("catalog").stream():
            data = snap.to_dict() or {}
            if "garment" in data:
                garments.append(Garment.model_validate(data["garment"]))
        garments.sort(key=lambda g: g.id)
        return garments

    async def get_garment(self, product_id: str) -> Garment | None:
        db = await self._db()
        snap = await db.collection("catalog").document(product_id).get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        if "garment" not in data:
            return None
        return Garment.model_validate(data["garment"])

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
        tracer = get_tracer("atelier_verve.firestore")
        with tracer.start_as_current_span("firestore.catalog.search") as span:
            set_redacted_attributes(
                span,
                {
                    "db.system": "firestore",
                    "db.name": self.database,
                    "catalog.category": category,
                    "catalog.has_query": bool(query.strip()),
                    "catalog.max_price_usd": max_price_usd,
                },
            )
            db = await self._db()
            cleaned_query = query.strip()

            if cleaned_query:
                query_vec, query_source = await self.embedder.embed_text(cleaned_query)
                if query_source == "vertex":
                    try:
                        vector_query = db.collection("catalog").find_nearest(
                            vector_field="embedding",
                            query_vector=Vector(query_vec),
                            distance_measure=DistanceMeasure.COSINE,
                            limit=max(limit * 2, 10),
                            distance_result_field="vector_distance",
                        )
                        results: list[GarmentSummary] = []
                        async for snap in vector_query.stream():
                            data = snap.to_dict() or {}
                            if "garment" not in data:
                                continue
                            garment = Garment.model_validate(data["garment"])
                            if not matches_garment_filters(
                                garment,
                                category=category,
                                max_price_usd=max_price_usd,
                                season=season,
                                in_stock_size=in_stock_size,
                            ):
                                continue
                            dist = float(data.get("vector_distance", 0.5))
                            results.append(to_garment_summary(garment, 1.0 - dist))
                            if len(results) >= limit:
                                break
                        span.set_attribute(
                            "catalog.retrieval", "firestore_find_nearest"
                        )
                        span.set_attribute("catalog.matched_count", len(results))
                        return results, "firestore_vector:vertex"
                    except Exception as exc:
                        logger.warning(
                            "firestore.vector_search_fallback",
                            error_type=type(exc).__name__,
                            message="Native find_nearest unavailable (e.g. index building); using cosine scan.",
                        )

            garments = await self.list_garments()
            filtered = [
                g
                for g in garments
                if matches_garment_filters(
                    g,
                    category=category,
                    max_price_usd=max_price_usd,
                    season=season,
                    in_stock_size=in_stock_size,
                )
            ]
            if cleaned_query:
                q_local = local_hash_embedding(cleaned_query, self.embedder.dimension)
                scored = [
                    (
                        cosine_similarity(
                            q_local,
                            local_hash_embedding(
                                build_garment_embedding_text(g.model_dump()),
                                self.embedder.dimension,
                            ),
                        ),
                        g,
                    )
                    for g in filtered
                ]
                scored.sort(key=lambda pair: (-pair[0], pair[1].id))
                positive = [pair for pair in scored if pair[0] > 0.0]
                if positive:
                    scored = positive
                out = [to_garment_summary(g, s) for s, g in scored[:limit]]
                backend_label = "firestore_scan:local_cosine"
            else:
                out = [to_garment_summary(g, 1.0) for g in filtered[:limit]]
                backend_label = "firestore_filter"

            span.set_attribute("catalog.retrieval", backend_label)
            span.set_attribute("catalog.matched_count", len(out))
            return out, backend_label

    async def get_bag(self, client_id: str) -> ShoppingBag:
        db = await self._db()
        snap = await db.collection("bags").document(client_id).get()
        if not snap.exists:
            return recompute_bag(client_id, [])
        return ShoppingBag.model_validate(snap.to_dict())

    async def save_bag(self, bag: ShoppingBag) -> ShoppingBag:
        db = await self._db()
        await (
            db.collection("bags")
            .document(bag.client_id)
            .set(bag.model_dump(mode="json"))
        )
        return bag

    async def create_order(self, order: OrderRecord) -> OrderRecord:
        db = await self._db()
        await (
            db.collection("orders")
            .document(order.order_id)
            .set(order.model_dump(mode="json"))
        )
        return order

    async def list_orders(self, client_id: str, limit: int = 20) -> list[OrderRecord]:
        db = await self._db()
        query = db.collection("orders").where(
            filter=FieldFilter("client_id", "==", client_id)
        )
        orders: list[OrderRecord] = []
        async for snap in query.stream():
            orders.append(OrderRecord.model_validate(snap.to_dict()))
        orders.sort(key=lambda o: o.created_at, reverse=True)
        return orders[:limit]

    async def create_approval(
        self, record: PendingApprovalRecord
    ) -> PendingApprovalRecord:
        db = await self._db()
        await (
            db.collection("approvals")
            .document(record.approval_id)
            .set(record.model_dump(mode="json"))
        )
        return record

    async def get_approval(self, approval_id: str) -> PendingApprovalRecord | None:
        db = await self._db()
        snap = await db.collection("approvals").document(approval_id).get()
        if not snap.exists:
            return None
        return PendingApprovalRecord.model_validate(snap.to_dict())

    async def list_pending_approvals(
        self, client_id: str
    ) -> list[PendingApprovalRecord]:
        db = await self._db()
        query = db.collection("approvals").where(
            filter=FieldFilter("client_id", "==", client_id)
        )
        pending: list[PendingApprovalRecord] = []
        async for snap in query.stream():
            rec = PendingApprovalRecord.model_validate(snap.to_dict())
            if rec.status == "pending":
                pending.append(rec)
        pending.sort(key=lambda r: r.created_at, reverse=True)
        return pending

    async def update_approval(
        self, record: PendingApprovalRecord
    ) -> PendingApprovalRecord:
        db = await self._db()
        await (
            db.collection("approvals")
            .document(record.approval_id)
            .set(record.model_dump(mode="json"))
        )
        return record

    async def add_memory(self, entry: MemoryEntry) -> MemoryEntry:
        db = await self._db()
        normalized = " ".join(entry.content.lower().split())
        doc_key = hashlib.sha256(
            f"{entry.client_id}:{normalized}".encode()
        ).hexdigest()[:24]
        await (
            db.collection("memories")
            .document(doc_key)
            .set(entry.model_dump(mode="json"))
        )
        return entry

    async def list_memories(
        self, client_id: str, *, query: str = "", limit: int = 10
    ) -> list[MemoryEntry]:
        db = await self._db()
        q = db.collection("memories").where(
            filter=FieldFilter("client_id", "==", client_id)
        )
        entries: list[MemoryEntry] = []
        async for snap in q.stream():
            entries.append(MemoryEntry.model_validate(snap.to_dict()))
        entries.sort(key=lambda e: e.created_at, reverse=True)
        if query.strip() and len(entries) > 1:
            q_vec = local_hash_embedding(query, 256)
            entries.sort(
                key=lambda e: (
                    -cosine_similarity(q_vec, local_hash_embedding(e.content, 256)),
                    e.created_at,
                )
            )
        return entries[:limit]
