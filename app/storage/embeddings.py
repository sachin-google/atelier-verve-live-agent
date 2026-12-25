"""Semantic embedding provider using ``gemini-embedding-001`` with local fallback.

Produces L2-normalized dense vectors (default 768 dimensions) compatible with
Firestore Native vector search (``DistanceMeasure.COSINE``) and the local SQLite
cosine-similarity fallback.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from typing import Any, Literal

from google import genai
from google.genai import types

from app.config import Settings
from app.observability.logging import get_logger
from app.observability.tracing import get_tracer, set_redacted_attributes

logger = get_logger("atelier_verve.embeddings")

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "tux": ("tuxedo", "dinner", "jacket", "black", "tie", "gala", "evening"),
    "tuxedo": ("dinner", "jacket", "black", "tie", "gala", "evening", "formal"),
    "formal": ("evening", "gala", "wedding", "black", "tie", "business", "tailoring"),
    "wedding": ("gala", "evening", "black", "tie", "shirt", "blazer", "dinner"),
    "jacket": ("blazer", "tailoring", "dinner", "overshirt", "coat"),
    "suit": ("blazer", "tailoring", "trousers", "shirt"),
    "pants": ("trousers", "pleat", "sartorial"),
    "slacks": ("trousers", "pleat"),
    "shoes": ("footwear", "loafers", "boots"),
    "shoe": ("footwear", "loafers", "boots"),
    "boots": ("footwear", "chelsea", "winter"),
    "loafers": ("footwear", "suede"),
    "sweater": ("knitwear", "crewneck", "cashmere", "knit"),
    "jumper": ("knitwear", "crewneck", "knit"),
    "coat": ("overcoat", "outerwear", "winter", "camel"),
    "cold": ("winter", "autumn", "overcoat", "cashmere", "boots", "scarf"),
    "warm": ("summer", "spring", "linen", "resort", "coastal", "breathable"),
    "beach": ("resort", "coastal", "summer", "linen"),
    "vacation": ("resort", "travel", "coastal", "weekend", "weekender"),
    "belt": ("accessories", "leather", "scarf"),
    "scarf": ("accessories", "cashmere", "winter"),
    "blue": ("navy", "midnight"),
    "brown": ("espresso", "cognac", "chestnut", "camel", "taupe"),
    "beige": ("taupe", "sand", "ivory", "camel"),
    "cream": ("ivory", "alabaster"),
    "green": ("olive", "sage"),
    "grey": ("charcoal", "slate"),
    "gray": ("charcoal", "slate"),
}


def l2_normalize(vec: list[float]) -> list[float]:
    """Returns an L2-normalized copy of ``vec`` (or zeros if norm is zero)."""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 1e-12:
        return [0.0] * len(vec)
    return [x / norm for x in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Computes cosine similarity clamped to ``[0.0, 1.0]``."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def local_hash_embedding(text: str, dimension: int = 768) -> list[float]:
    """Deterministic, offline feature-hashed vector for local/test fallback."""
    vec = [0.0] * dimension
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return vec

    features: list[tuple[str, float]] = []
    for tok in tokens:
        features.append((f"w:{tok}", 1.5))
        if len(tok) > 4 and tok.endswith("s"):
            features.append((f"w:{tok[:-1]}", 0.8))
        for syn in _SYNONYMS.get(tok, ()):
            features.append((f"w:{syn}", 0.7))
    for i in range(len(tokens) - 1):
        features.append((f"b:{tokens[i]}_{tokens[i + 1]}", 1.0))

    for feat, weight in features:
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % dimension
        vec[idx] += weight
    return l2_normalize(vec)


class EmbeddingProvider:
    """Generates semantic embeddings via Vertex AI or deterministic local hashing."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: Any | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self.mode: Literal["auto", "vertex", "local"] = settings.embedding_mode
        self.model_id = settings.embedding_model_id
        self.dimension = settings.embedding_dimension
        self.project_id = settings.resolved_project_id
        self.location = settings.embedding_location
        self.use_enterprise = settings.google_genai_use_enterprise
        self.timeout_seconds = timeout_seconds
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            kwargs: dict[str, Any] = {
                "enterprise": self.use_enterprise,
                "location": self.location,
                "http_options": types.HttpOptions(api_version="v1"),
            }
            if self.project_id:
                kwargs["project"] = self.project_id
            self._client = genai.Client(**kwargs)
        return self._client

    async def embed_text(self, text: str) -> tuple[list[float], str]:
        """Embeds ``text`` and returns ``(vector, source)`` (``vertex`` or ``local``)."""
        if self.mode == "local" or (self.mode == "auto" and not self.project_id):
            return local_hash_embedding(text, self.dimension), "local"

        tracer = get_tracer("atelier_verve.embeddings")
        with tracer.start_as_current_span("embeddings.embed_text") as span:
            set_redacted_attributes(
                span,
                {
                    "embedding.model": self.model_id,
                    "embedding.dimension": self.dimension,
                    "embedding.mode": self.mode,
                },
            )
            try:
                client = self._get_client()
                response = await asyncio.wait_for(
                    client.aio.models.embed_content(
                        model=self.model_id,
                        contents=text,
                        config=types.EmbedContentConfig(
                            output_dimensionality=self.dimension
                        ),
                    ),
                    timeout=self.timeout_seconds,
                )
                values = list(response.embeddings[0].values)
                span.set_attribute("embedding.source", "vertex")
                return l2_normalize(values), "vertex"
            except Exception as exc:
                span.set_attribute("embedding.error_type", type(exc).__name__)
                if self.mode == "vertex":
                    raise
                logger.warning(
                    "embeddings.vertex_fallback",
                    model=self.model_id,
                    error_type=type(exc).__name__,
                    message="Falling back to deterministic local hash embedding.",
                )
                span.set_attribute("embedding.source", "local")
                return local_hash_embedding(text, self.dimension), "local"
