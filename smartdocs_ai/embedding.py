"""Embedding with batching, bounded retries and honest accounting."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Sequence

from langchain_core.embeddings import Embeddings

from .config import Settings, get_settings
from .providers import build_embeddings

logger = logging.getLogger(__name__)


@dataclass
class EmbeddingOutcome:
    """Per-text result of an embedding run. ``vectors[i]`` is None if text i failed."""

    vectors: list[list[float] | None]
    attempts: int = 0  # number of texts sent to the provider, including retries
    errors: dict[int, str] = field(default_factory=dict)  # text index -> last error

    @property
    def successes(self) -> int:
        return sum(v is not None for v in self.vectors)

    @property
    def failures(self) -> int:
        return len(self.vectors) - self.successes

    @property
    def dimensions(self) -> int | None:
        return next((len(v) for v in self.vectors if v is not None), None)


class EmbeddingService:
    def __init__(
        self,
        embeddings: Embeddings,
        provider: str,
        model_name: str,
        batch_size: int = 64,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
    ):
        self.embeddings = embeddings
        self.provider = provider
        self.model_name = model_name
        self.batch_size = max(1, batch_size)
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = backoff_seconds

    def embed_query(self, text: str) -> list[float]:
        return list(self.embeddings.embed_query(text))

    def embed_texts(self, texts: Sequence[str], on_batch: Callable[[], None] | None = None) -> EmbeddingOutcome:
        """``on_batch`` is called before each batch (the worker renews its job lease there)."""
        outcome = EmbeddingOutcome(vectors=[None] * len(texts))
        for start in range(0, len(texts), self.batch_size):
            if on_batch is not None:
                on_batch()
            batch = list(texts[start : start + self.batch_size])
            for attempt in range(self.max_retries + 1):
                outcome.attempts += len(batch)
                try:
                    vectors = self.embeddings.embed_documents(batch)
                    if len(vectors) != len(batch):
                        raise ValueError(f"provider returned {len(vectors)} vectors for {len(batch)} texts")
                    for offset, vec in enumerate(vectors):
                        outcome.vectors[start + offset] = list(vec)
                        outcome.errors.pop(start + offset, None)
                    break
                except Exception as exc:  # provider SDKs raise many unrelated types
                    logger.warning("Embedding batch at %d failed (attempt %d): %s", start, attempt + 1, exc)
                    for offset in range(len(batch)):
                        outcome.errors[start + offset] = f"{type(exc).__name__}: {exc}"
                    if attempt < self.max_retries and self.backoff_seconds:
                        time.sleep(self.backoff_seconds * (attempt + 1))
        return outcome


_SERVICE_LOCK = threading.Lock()


def get_embedding_service() -> EmbeddingService:
    """Process-wide embedder; construction is serialised so concurrent first requests load the
    model once."""
    with _SERVICE_LOCK:
        return _build_embedding_service()


@lru_cache(maxsize=1)
def _build_embedding_service() -> EmbeddingService:
    s: Settings = get_settings()
    return EmbeddingService(
        build_embeddings(s),
        provider=s.embeddings_provider,
        model_name=s.embedding_model_name,
        batch_size=s.embed_batch_size,
        max_retries=s.embed_max_retries,
        backoff_seconds=s.embed_retry_backoff_seconds,
    )
