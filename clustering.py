from __future__ import annotations

from typing import Any, Dict, List

import numpy as np
from sklearn.cluster import KMeans

from .vector_store import vector_store_manager
from .utils import top_n_keywords


def _get_embeddings_and_metadatas() -> tuple[np.ndarray, List[Dict[str, Any]]]:
    collection = vector_store_manager.db._collection  # type: ignore[attr-defined]
    data = collection.get(include=["embeddings", "metadatas", "documents"])  # type: ignore[attr-defined]
    embeddings = np.array(data.get("embeddings", []), dtype=float)
    metadatas = data.get("metadatas", []) or [{} for _ in range(len(embeddings))]
    documents = data.get("documents", []) or [""] * len(embeddings)
    # attach raw text for simple keyword summaries
    for i, meta in enumerate(metadatas):
        meta["_text"] = documents[i]
    return embeddings, metadatas


def summarize_clusters(num_clusters: int = 5, max_labels: int = 5) -> List[Dict[str, Any]]:
    X, metas = _get_embeddings_and_metadatas()
    if X.size == 0:
        return []

    k = max(1, min(num_clusters, len(X)))
    model = KMeans(n_clusters=k, n_init=10, random_state=42)
    labels = model.fit_predict(X)

    clusters: List[Dict[str, Any]] = []
    for cluster_id in range(k):
        idx = np.where(labels == cluster_id)[0]
        size = int(len(idx))
        texts = [metas[i].get("_text", "") for i in idx]
        joined = "\n".join(texts)
        keywords = top_n_keywords(joined, n=max_labels)
        sources = list({metas[i].get("source", "unknown") for i in idx})
        clusters.append(
            {
                "cluster": int(cluster_id),
                "size": size,
                "labels": keywords,
                "sources": sources,
            }
        )

    clusters.sort(key=lambda c: c["size"], reverse=True)
    return clusters


