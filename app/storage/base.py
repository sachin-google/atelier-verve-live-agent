"""Abstract persistence interface and shared domain helpers for Atelier Verve."""

from __future__ import annotations

import abc
from datetime import UTC, datetime

from app.data.catalog import SYNTHETIC_CATALOG, build_garment_embedding_text
from app.models.schemas import (
    BagItem,
    Garment,
    GarmentSummary,
    MemoryEntry,
    OrderRecord,
    PendingApprovalRecord,
    ShoppingBag,
)
from app.storage.embeddings import EmbeddingProvider


def utc_now_iso() -> str:
    """Returns the current UTC timestamp as an ISO-8601 string."""
    return datetime.now(UTC).isoformat()


def recompute_bag(
    client_id: str,
    items: list[BagItem],
    *,
    discount_code: str | None = None,
    discount_percent: int = 0,
) -> ShoppingBag:
    """Computes authoritative shopping bag totals on the server."""
    normalized_items = [
        item.model_copy(update={"line_total_usd": item.unit_price_usd * item.quantity})
        for item in items
        if item.quantity > 0
    ]
    subtotal = sum(item.line_total_usd for item in normalized_items)
    item_count = sum(item.quantity for item in normalized_items)
    pct = max(0, min(30, int(discount_percent))) if normalized_items else 0
    code = discount_code if (pct > 0 and normalized_items) else None
    discount_amount = round(subtotal * pct / 100)
    total = max(0, subtotal - discount_amount)
    return ShoppingBag(
        client_id=client_id,
        items=normalized_items,
        item_count=item_count,
        subtotal_usd=subtotal,
        discount_code=code,
        discount_percent=pct,
        discount_amount_usd=discount_amount,
        total_usd=total,
        updated_at=utc_now_iso(),
    )


def matches_garment_filters(
    garment: Garment,
    *,
    category: str = "all",
    max_price_usd: int | None = None,
    season: str | None = None,
    in_stock_size: str | None = None,
) -> bool:
    """Evaluates structured catalog filters against a :class:`Garment`."""
    if category and category != "all" and garment.category != category:
        return False
    if max_price_usd is not None and garment.price_usd > max_price_usd:
        return False
    if season:
        wanted = season.strip().lower()
        seasons = {s.lower() for s in garment.seasons}
        if wanted not in seasons and "all-season" not in seasons:
            return False
    if in_stock_size:
        wanted_size = in_stock_size.strip().lower()
        in_stock = {s.lower() for s in garment.in_stock_sizes}
        if wanted_size not in in_stock:
            return False
    return True


def to_garment_summary(garment: Garment, score: float) -> GarmentSummary:
    """Converts a :class:`Garment` and similarity score into a :class:`GarmentSummary`."""
    return GarmentSummary(
        id=garment.id,
        name=garment.name,
        category=garment.category,
        color=garment.color,
        price_usd=garment.price_usd,
        fit=garment.fit,
        in_stock_sizes=garment.in_stock_sizes,
        occasions=list(garment.occasions),
        similarity_score=round(max(0.0, min(1.0, score)), 4),
    )


class AtelierStore(abc.ABC):
    """Persistent store for catalog vectors, bags, orders, HITL approvals, and memory."""

    backend_name: str

    @abc.abstractmethod
    async def initialize(self) -> None:
        """Initializes schema/connections and ensures the store is ready."""

    @abc.abstractmethod
    async def close(self) -> None:
        """Releases underlying database connections or clients."""

    @abc.abstractmethod
    async def upsert_catalog_item(
        self, garment: Garment, embedding: list[float], embedding_source: str
    ) -> None:
        """Inserts or updates a garment and its semantic embedding vector."""

    @abc.abstractmethod
    async def list_garments(self) -> list[Garment]:
        """Returns all catalog garments sorted by ID."""

    @abc.abstractmethod
    async def get_garment(self, product_id: str) -> Garment | None:
        """Returns a single garment by ID, or ``None`` if absent."""

    @abc.abstractmethod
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
        """Runs vector similarity search + structured filters; returns (items, backend)."""

    @abc.abstractmethod
    async def get_bag(self, client_id: str) -> ShoppingBag:
        """Loads the persistent shopping bag for ``client_id``."""

    @abc.abstractmethod
    async def save_bag(self, bag: ShoppingBag) -> ShoppingBag:
        """Persists and returns ``bag``."""

    @abc.abstractmethod
    async def create_order(self, order: OrderRecord) -> OrderRecord:
        """Persists a confirmed synthetic checkout order."""

    @abc.abstractmethod
    async def list_orders(self, client_id: str, limit: int = 20) -> list[OrderRecord]:
        """Returns recent orders for ``client_id`` newest-first."""

    @abc.abstractmethod
    async def create_approval(
        self, record: PendingApprovalRecord
    ) -> PendingApprovalRecord:
        """Persists a pending HITL approval request."""

    @abc.abstractmethod
    async def get_approval(self, approval_id: str) -> PendingApprovalRecord | None:
        """Fetches a HITL approval record by ID."""

    @abc.abstractmethod
    async def list_pending_approvals(
        self, client_id: str
    ) -> list[PendingApprovalRecord]:
        """Lists all currently pending HITL approvals for ``client_id``."""

    @abc.abstractmethod
    async def update_approval(
        self, record: PendingApprovalRecord
    ) -> PendingApprovalRecord:
        """Updates a HITL approval record after a human decision."""

    @abc.abstractmethod
    async def add_memory(self, entry: MemoryEntry) -> MemoryEntry:
        """Persists a PII-scrubbed client preference memory (deduplicated)."""

    @abc.abstractmethod
    async def list_memories(
        self, client_id: str, *, query: str = "", limit: int = 10
    ) -> list[MemoryEntry]:
        """Returns saved memories for ``client_id``, ranked by relevance when queried."""


async def seed_store_if_empty(
    store: AtelierStore,
    embedder: EmbeddingProvider,
    *,
    force: bool = False,
) -> int:
    """Seeds the synthetic 10-item catalog with embeddings if empty (or forced)."""
    existing = await store.list_garments()
    if len(existing) >= len(SYNTHETIC_CATALOG) and not force:
        return 0

    count = 0
    for raw in SYNTHETIC_CATALOG:
        garment = Garment.model_validate(raw)
        text = build_garment_embedding_text(raw)
        vector, source = await embedder.embed_text(text)
        await store.upsert_catalog_item(garment, vector, source)
        count += 1
    return count
