#!/usr/bin/env python3
"""Seed the configured Atelier Verve store (Firestore or SQLite) with catalog vectors.

Usage:
    uv run python scripts/seed_catalog.py --force
    STORAGE_BACKEND=firestore FIRESTORE_DATABASE=atelier-verve \\
        EMBEDDING_MODE=vertex GOOGLE_CLOUD_PROJECT=your-project \\
        uv run python scripts/seed_catalog.py --force
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import get_settings  # noqa: E402
from app.data.catalog import SYNTHETIC_CATALOG  # noqa: E402
from app.observability.logging import configure_logging, get_logger  # noqa: E402
from app.storage.base import seed_store_if_empty  # noqa: E402
from app.storage.embeddings import EmbeddingProvider  # noqa: E402
from app.storage.factory import build_store  # noqa: E402

logger = get_logger("atelier_verve.scripts.seed_catalog")


async def _run(*, force: bool, verify_query: str) -> int:
    settings = get_settings()
    configure_logging(
        level=settings.log_level,
        project_id=settings.resolved_project_id,
        service_name=settings.otel_service_name,
    )
    embedder = EmbeddingProvider(settings)
    store = build_store(settings, embedder)
    await store.initialize()
    try:
        seeded = await seed_store_if_empty(store, embedder, force=force)
        garments = await store.list_garments()
        logger.info(
            "seed_catalog.completed",
            backend=store.backend_name,
            embedding_mode=settings.embedding_mode,
            embedding_model=settings.embedding_model_id,
            embedding_dimension=settings.embedding_dimension,
            force=force,
            seeded_count=seeded,
            total_catalog_count=len(garments),
            expected_count=len(SYNTHETIC_CATALOG),
        )
        if verify_query.strip():
            matches, retrieval_backend = await store.search_garments(
                verify_query.strip(), limit=3
            )
            logger.info(
                "seed_catalog.verified_query",
                query=verify_query.strip(),
                retrieval_backend=retrieval_backend,
                top_ids=[m.id for m in matches],
                top_scores=[m.similarity_score for m in matches],
            )
        return 0 if len(garments) >= len(SYNTHETIC_CATALOG) else 1
    finally:
        await store.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Seed the synthetic Atelier Verve catalog and 768-d embeddings."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-embed and overwrite all catalog documents even if already seeded.",
    )
    parser.add_argument(
        "--verify-query",
        default="",
        help="Optional semantic query to run after seeding to verify retrieval.",
    )
    args = parser.parse_args()
    return asyncio.run(_run(force=args.force, verify_query=args.verify_query))


if __name__ == "__main__":
    raise SystemExit(main())
