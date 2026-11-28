"""Ranking metrics for retrieval evaluation. Pure functions: no database, no model.

A query's ground truth is a set of *judgments* (relevant passages), each with a graded relevance
(1 = partially relevant, 2 = relevant, 3 = directly answers). Retrieval returns a ranked list of
chunks; each chunk is mapped to the judgments whose passage it contains (possibly none, possibly
several - overlapping chunks can contain the same passage).

Conventions (documented because the literature varies):

- Recall@k: judgments found in the top k / all judgments. A judgment is found once, however many
  retrieved chunks contain it.
- Precision@k: retrieved chunks in the top k that contain at least one judgment / k. The
  denominator is k even when fewer than k chunks were returned (returning less is not rewarded).
- MRR: 1 / rank of the first relevant chunk in the retrieved list, 0 if none was retrieved.
- nDCG@k: DCG with gain 2^grade - 1 and discount log2(rank + 1). A chunk earns the gain of the
  best judgment it is the *first* to retrieve; a chunk repeating already-found passages earns 0,
  so duplicates cannot inflate the score. The ideal DCG ranks the judgments' grades descending,
  one per position.
- A query with no judgments (unanswerable) has no defined recall, MRR or nDCG, and precision is
  meaningless for it: every metric is None, and aggregates skip None values (reporting how many
  queries each mean is over) instead of counting them as 0 or 1.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import fmean
from typing import Iterable, Mapping, Sequence

CUTOFFS = (5, 10)
METRIC_NAMES = ("recall@5", "recall@10", "precision@5", "precision@10", "mrr", "ndcg@10")
MAX_K = max(CUTOFFS)


@dataclass(frozen=True)
class RankingMetrics:
    recall_at: dict[int, float | None]
    precision_at: dict[int, float | None]
    mrr: float | None
    ndcg_at_10: float | None
    first_relevant_rank: int | None

    def as_dict(self) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for k in CUTOFFS:
            out[f"recall@{k}"] = self.recall_at[k]
        for k in CUTOFFS:
            out[f"precision@{k}"] = self.precision_at[k]
        out["mrr"] = self.mrr
        out["ndcg@10"] = self.ndcg_at_10
        return out


def _dcg(gains: Iterable[float]) -> float:
    return sum(g / math.log2(rank + 1) for rank, g in enumerate(gains, start=1))


def _gain(grade: int) -> float:
    return float(2 ** grade - 1)


def ranking_metrics(retrieved: Sequence[set[str]], grades: Mapping[str, int]) -> RankingMetrics:
    """``retrieved``: for each rank (best first), the keys of the judgments that chunk contains.
    ``grades``: every judgment of the query and its grade (>= 1). Empty = unanswerable query."""
    if any(g < 1 for g in grades.values()):
        raise ValueError("judgment grades must be >= 1")
    if not grades:
        return RankingMetrics({k: None for k in CUTOFFS}, {k: None for k in CUTOFFS}, None, None, None)

    relevant_at = [bool(keys & grades.keys()) for keys in retrieved]
    first = next((i for i, rel in enumerate(relevant_at, start=1) if rel), None)

    found: set[str] = set()
    found_by_rank: list[int] = []  # judgments found within the first i ranks
    gains: list[float] = []
    for keys in retrieved:
        new = (keys & grades.keys()) - found
        gains.append(_gain(max(grades[j] for j in new)) if new else 0.0)
        found |= new
        found_by_rank.append(len(found))

    def found_within(k: int) -> int:
        return found_by_rank[min(k, len(found_by_rank)) - 1] if found_by_rank else 0

    total = len(grades)
    recall = {k: found_within(k) / total for k in CUTOFFS}
    precision = {k: sum(relevant_at[:k]) / k for k in CUTOFFS}
    ideal = _dcg(_gain(g) for g in sorted(grades.values(), reverse=True)[:MAX_K])
    ndcg = _dcg(gains[:MAX_K]) / ideal
    return RankingMetrics(recall, precision, (1.0 / first) if first else 0.0, ndcg, first)


def aggregate(per_query: Sequence[Mapping[str, float | None]]) -> dict[str, dict[str, float | int | None]]:
    """Mean of each metric over the queries where it is defined, with the count it is over."""
    out: dict[str, dict[str, float | int | None]] = {}
    for name in METRIC_NAMES:
        values = [m[name] for m in per_query if m.get(name) is not None]
        out[name] = {"mean": fmean(values) if values else None, "n": len(values)}
    return out
