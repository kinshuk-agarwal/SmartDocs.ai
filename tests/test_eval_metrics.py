"""Retrieval metrics against hand-computed values."""
from __future__ import annotations

import math

import pytest

from smartdocs_ai.eval_metrics import aggregate, ranking_metrics


def approx(x):
    return pytest.approx(x, abs=1e-9)


def test_single_relevant_passage_at_rank_three():
    retrieved = [set(), set(), {"a"}, set(), set(), set(), set(), set(), set(), set()]
    m = ranking_metrics(retrieved, {"a": 3})
    assert m.first_relevant_rank == 3
    assert m.mrr == approx(1 / 3)
    assert (m.recall_at[5], m.recall_at[10]) == (1.0, 1.0)
    assert (m.precision_at[5], m.precision_at[10]) == (approx(0.2), approx(0.1))
    # DCG = 7 / log2(4) = 3.5; ideal = 7 / log2(2) = 7
    assert m.ndcg_at_10 == approx(0.5)


def test_graded_judgments_partial_recall_and_ndcg():
    # Judgments: a (grade 3), b (grade 1), c (grade 2). Retrieved: b at 1, a at 6, c never.
    retrieved = [{"b"}, set(), set(), set(), set(), {"a"}, set(), set(), set(), set()]
    m = ranking_metrics(retrieved, {"a": 3, "b": 1, "c": 2})
    assert m.mrr == 1.0
    assert m.recall_at[5] == approx(1 / 3) and m.recall_at[10] == approx(2 / 3)
    assert m.precision_at[5] == approx(1 / 5) and m.precision_at[10] == approx(2 / 10)
    dcg = 1 / math.log2(2) + 7 / math.log2(7)
    ideal = 7 / math.log2(2) + 3 / math.log2(3) + 1 / math.log2(4)
    assert m.ndcg_at_10 == approx(dcg / ideal)


def test_duplicate_chunks_count_for_precision_but_not_twice_for_recall_or_ndcg():
    # Two overlapping chunks both contain passage a; nothing else is relevant.
    m = ranking_metrics([{"a"}, {"a"}], {"a": 2})
    assert m.recall_at[5] == 1.0
    assert m.precision_at[5] == approx(2 / 5)  # both chunks are relevant content
    assert m.ndcg_at_10 == approx(1.0)  # the repeat earns no extra gain: still exactly ideal


def test_one_chunk_containing_two_judgments_finds_both():
    m = ranking_metrics([{"a", "b"}], {"a": 1, "b": 3})
    assert m.recall_at[5] == 1.0
    ideal = 7 / math.log2(2) + 1 / math.log2(3)
    assert m.ndcg_at_10 == approx(7 / ideal)  # one position earns the better grade


def test_nothing_relevant_retrieved_scores_zero():
    m = ranking_metrics([set()] * 10, {"a": 2})
    assert (m.mrr, m.recall_at[10], m.precision_at[10], m.ndcg_at_10, m.first_relevant_rank) == (0.0, 0.0, 0.0, 0.0, None)


def test_fewer_results_than_k_keep_k_as_precision_denominator():
    m = ranking_metrics([{"a"}], {"a": 1})
    assert m.precision_at[5] == approx(0.2) and m.precision_at[10] == approx(0.1)
    assert ranking_metrics([], {"a": 1}).recall_at[10] == 0.0


def test_unanswerable_query_has_no_defined_metrics():
    m = ranking_metrics([{"x"}, set()], {})
    assert m.as_dict() == {k: None for k in ("recall@5", "recall@10", "precision@5", "precision@10", "mrr", "ndcg@10")}
    assert m.first_relevant_rank is None


def test_invalid_grade_is_rejected():
    with pytest.raises(ValueError):
        ranking_metrics([], {"a": 0})


def test_aggregate_skips_undefined_values_and_reports_counts():
    answered = ranking_metrics([{"a"}], {"a": 3}).as_dict()
    missed = ranking_metrics([set()], {"a": 3}).as_dict()
    unanswerable = ranking_metrics([set()], {}).as_dict()
    agg = aggregate([answered, missed, unanswerable])
    assert agg["mrr"] == {"mean": 0.5, "n": 2}
    assert agg["recall@10"] == {"mean": 0.5, "n": 2}
    assert aggregate([unanswerable])["ndcg@10"] == {"mean": None, "n": 0}
