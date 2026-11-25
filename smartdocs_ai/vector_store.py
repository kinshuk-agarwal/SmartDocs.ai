"""Chroma retrieval index.

Phase 1 talks to ``chromadb`` directly instead of through ``langchain-chroma``:
embeddings are computed by :mod:`smartdocs_ai.embedding` *before* writing, so
embedding failures and vector-write failures are tracked separately, chunk IDs
are explicit, and every write can be verified by reading the IDs back.

Chroma is a derived index; the SQL tables are the system of record.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Sequence

import chromadb
from chromadb.config import Settings as ChromaSettings

from .config import Settings, get_settings
from .errors import IndexConfigurationError


@dataclass
class VectorHit:
    chunk_id: str
    distance: float
    metadata: dict[str, Any]


class VectorIndex:
    """One versioned Chroma collection, bound to a single embedding model."""

    def __init__(self, persist_directory: str, collection_name: str, index_version: str, embedding_model: str):
        self.persist_directory = persist_directory
        self.collection_name = collection_name
        self.index_version = index_version
        self.embedding_model = embedding_model
        self._client = chromadb.PersistentClient(
            path=persist_directory, settings=ChromaSettings(anonymized_telemetry=False)
        )
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            embedding_function=None,  # vectors are always supplied explicitly
            metadata={
                "hnsw:space": "cosine",
                "index_version": index_version,
                "embedding_model": embedding_model,
            },
        )
        built_with = (self._collection.metadata or {}).get("embedding_model")
        if built_with and built_with != embedding_model:
            # Mixing vectors from different models in one collection silently
            # corrupts retrieval. Refuse, rather than overwrite the index.
            raise IndexConfigurationError(
                f"Collection {collection_name!r} was built with embedding model {built_with!r} but the "
                f"configured model is {embedding_model!r}. Set INDEX_VERSION to a new value to build a "
                f"new index; the existing collection is left untouched."
            )

    # ------------------------------------------------------------------ writes

    def upsert(
        self,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Sequence[str],
        metadatas: Sequence[dict[str, Any]],
    ) -> None:
        if ids:
            self._collection.upsert(
                ids=list(ids), embeddings=[list(e) for e in embeddings],
                documents=list(documents), metadatas=list(metadatas),
            )

    def update_metadata(self, ids: Sequence[str], patch: dict[str, Any]) -> None:
        """Merge ``patch`` into the metadata of ``ids`` without re-embedding. A ``None`` value removes
        that key (Chroma semantics), so a patch always carries every key it manages."""
        if ids:
            self._collection.update(ids=list(ids), metadatas=[dict(patch) for _ in ids])

    def metadata_for(self, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        if not ids:
            return {}
        found = self._collection.get(ids=list(ids), include=["metadatas"])
        return {cid: meta or {} for cid, meta in zip(found["ids"], found["metadatas"])}

    def delete_ids(self, ids: Sequence[str]) -> None:
        if ids:
            self._collection.delete(ids=list(ids))

    def delete_where(self, where: dict[str, Any]) -> None:
        self._collection.delete(where=where)

    # ------------------------------------------------------------------ reads

    def existing_ids(self, ids: Sequence[str]) -> set[str]:
        """IDs (from ``ids``) that are actually present in the collection."""
        if not ids:
            return set()
        found = self._collection.get(ids=list(ids), include=[])
        return set(found["ids"])

    def ids_where(self, where: dict[str, Any]) -> set[str]:
        return set(self._collection.get(where=where, include=[])["ids"])

    def all_ids(self) -> set[str]:
        return set(self._collection.get(include=[])["ids"])

    def query(
        self, embedding: Sequence[float], k: int, tenant_id: str, document_ids: Sequence[str] | None = None
    ) -> list[VectorHit]:
        """Nearest chunks for one tenant, optionally restricted to the given documents."""
        if self.count() == 0:
            return []
        where: dict[str, Any] = {"tenant_id": tenant_id}
        if document_ids:
            where = {"$and": [where, {"document_id": {"$in": list(document_ids)}}]}
        res = self._collection.query(
            query_embeddings=[list(embedding)],
            n_results=k,
            where=where,
            include=["metadatas", "distances"],
        )
        return [
            VectorHit(chunk_id=cid, distance=float(dist), metadata=meta or {})
            for cid, dist, meta in zip(res["ids"][0], res["distances"][0], res["metadatas"][0])
        ]

    def get_all(self, tenant_id: str) -> dict[str, Any]:
        return self._collection.get(
            where={"tenant_id": tenant_id}, include=["embeddings", "metadatas", "documents"]
        )

    def count(self) -> int:
        return int(self._collection.count())


_INDEX_LOCK = threading.Lock()


def get_vector_index() -> VectorIndex:
    """Process-wide index. Construction is serialised: FastAPI runs sync endpoints in a thread
    pool, and two concurrent first requests building two Chroma PersistentClients for the same
    path corrupts Chroma's client registry ("Could not connect to tenant default_tenant")."""
    with _INDEX_LOCK:
        return _build_vector_index()


@lru_cache(maxsize=1)
def _build_vector_index() -> VectorIndex:
    settings: Settings = get_settings()
    settings.chroma_persist_dir.mkdir(parents=True, exist_ok=True)
    return VectorIndex(
        persist_directory=str(settings.chroma_persist_dir),
        collection_name=settings.chroma_collection,
        index_version=settings.index_version,
        embedding_model=settings.embedding_model_name,
    )
