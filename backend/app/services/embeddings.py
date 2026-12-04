from __future__ import annotations
import logging
import time
from collections import OrderedDict

from app.config import get_settings
from app.services.openai_client import get_openai_client
from app.services.openai_keys import openai_key_for_site

settings = get_settings()
logger = logging.getLogger("zunkiree.embeddings")

# In-process cache of QUERY embeddings: the same question (whitespace-normalised, case kept, so the vector is exactly what OpenAI
# returns for that text) is embedded once per hour. Greetings, tapped chips and repeated questions then skip a ~1.7 s network call.
# Bounded (LRU) so it cannot grow without limit. Only the hot query path (create_embedding) uses it; ingestion's batch calls never do.
QUERY_EMBEDDING_CACHE_SIZE = 1000
QUERY_EMBEDDING_CACHE_TTL_SECONDS = 3600.0


def normalize_query(text: str) -> str:
    """Trim and collapse runs of whitespace. Case and wording are untouched, so a cache hit returns exactly the vector a fresh call would."""
    return " ".join(text.split())


class QueryEmbeddingCache:
    """LRU with a time limit. Not thread-safe, which is fine: it is only touched from the event loop."""

    def __init__(self, max_entries: int = QUERY_EMBEDDING_CACHE_SIZE, ttl_seconds: float = QUERY_EMBEDDING_CACHE_TTL_SECONDS, clock=time.monotonic):
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._items: OrderedDict[str, tuple[float, list[float]]] = OrderedDict()

    def get(self, key: str) -> list[float] | None:
        entry = self._items.get(key)
        if entry is None:
            return None
        stored_at, vector = entry
        if self.clock() - stored_at > self.ttl_seconds:
            del self._items[key]
            return None
        self._items.move_to_end(key)
        return vector

    def put(self, key: str, vector: list[float]) -> None:
        self._items[key] = (self.clock(), vector)
        self._items.move_to_end(key)
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)


class EmbeddingService:
    def __init__(self, kind: str = "embeddings", cache: QueryEmbeddingCache | None = None, *, site_id: str | None = None):
        # `site_id` is set only for a site on its own OpenAI key (see openai_keys.py); the model and dimensions are the same either
        # way, so vectors stored with one key and queried with the other still match.
        key = openai_key_for_site(site_id)
        self.client = get_openai_client(kind, api_key=key, key_profile_site=site_id) if key else get_openai_client(kind)
        self.model = settings.embedding_model
        self.dimensions = settings.embedding_dimensions
        # Only the hot retrieval service ("embeddings") caches; the background (ingestion) service does not.
        self.cache = cache if cache is not None else (QueryEmbeddingCache() if kind == "embeddings" else None)

    async def create_embedding(self, text: str) -> list[float]:
        """Create embedding for a single text (cached per normalised question on the hot path)."""
        key = normalize_query(text) if self.cache is not None else ""
        if self.cache is not None and key:
            cached = self.cache.get(key)
            if cached is not None:
                logger.info("[EMBED-CACHE] hit entries=%d", len(self.cache))
                return list(cached)
        response = await self.client.embeddings.create(
            model=self.model,
            input=text,
            dimensions=self.dimensions,
        )
        vector = response.data[0].embedding
        if self.cache is not None and key:
            self.cache.put(key, list(vector))
        return vector

    async def create_embeddings(self, texts: list[str]) -> list[list[float]]:
        """Create embeddings for multiple texts."""
        if not texts:
            return []

        response = await self.client.embeddings.create(
            model=self.model,
            input=texts,
            dimensions=self.dimensions,
        )
        return [item.embedding for item in response.data]


# Singleton instance — bound to the "embeddings" profile (8s timeout, 1
# retry). Used by the hot RAG retrieval path, which is voice-budgeted.
_embedding_service: EmbeddingService | None = None

# Singleton instance for background/bulk work — bound to the "background"
# profile (120s timeout, 2 retries) so a single-item ingest or an inbound
# webhook's per-row embed doesn't fail outright on a slow OpenAI call.
_background_embedding_service: EmbeddingService | None = None


# Embedding services for sites on their own OpenAI key, one per (kind, site). Never used for a site on the global key.
_site_embedding_services: dict[tuple[str, str], EmbeddingService] = {}


def _site_embedding_service(kind: str, site_id: str) -> EmbeddingService:
    cache_key = (kind, site_id)
    if cache_key not in _site_embedding_services:
        _site_embedding_services[cache_key] = EmbeddingService(kind=kind, site_id=site_id)
    return _site_embedding_services[cache_key]


def get_embedding_service(site_id: str | None = None) -> EmbeddingService:
    """The hot-path embedding service. With a `site_id` that uses its own OpenAI key, a service bound to that key; else the global one."""
    if openai_key_for_site(site_id):
        return _site_embedding_service("embeddings", site_id)
    global _embedding_service
    if _embedding_service is None:
        _embedding_service = EmbeddingService()
    return _embedding_service


def get_background_embedding_service(site_id: str | None = None) -> EmbeddingService:
    if openai_key_for_site(site_id):
        return _site_embedding_service("background", site_id)
    global _background_embedding_service
    if _background_embedding_service is None:
        _background_embedding_service = EmbeddingService(kind="background")
    return _background_embedding_service
