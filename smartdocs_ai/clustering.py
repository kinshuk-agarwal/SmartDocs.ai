from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.cluster import KMeans

from .utils import top_n_keywords
from .vector_store import VectorIndex


def summarize_clusters(
    index: VectorIndex,
    tenant_id: str,
    allowed_ids: set[str],
    num_clusters: int = 5,
    max_labels: int = 5,
) -> list[dict[str, Any]]:
    """KMeans over the tenant's *served* vectors (``allowed_ids`` comes from SQL)."""
    data = index.get_all(tenant_id)
    ids = data.get("ids") or []
    keep = [i for i, cid in enumerate(ids) if cid in allowed_ids]
    embeddings = data.get("embeddings")
    if not keep or embeddings is None or len(embeddings) == 0:
        return []
    X = np.asarray(embeddings, dtype=float)[keep]
    metas = [(data.get("metadatas") or [{}] * len(ids))[i] or {} for i in keep]
    documents = [(data.get("documents") or [""] * len(ids))[i] or "" for i in keep]

    k = max(1, min(num_clusters, len(X)))
    labels = KMeans(n_clusters=k, n_init=10, random_state=42).fit_predict(X)

    clusters: list[dict[str, Any]] = []
    for cluster_id in range(k):
        idx = np.where(labels == cluster_id)[0]
        clusters.append(
            {
                "cluster": int(cluster_id),
                "size": int(len(idx)),
                "labels": top_n_keywords("\n".join(documents[i] for i in idx), n=max_labels),
                "sources": sorted({metas[i].get("source", "unknown") for i in idx}),
            }
        )
    clusters.sort(key=lambda c: c["size"], reverse=True)
    return clusters
