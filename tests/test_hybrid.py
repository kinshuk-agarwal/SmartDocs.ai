"""Adaptive hybrid retrieval: routing, BM25, RRF, and that every strategy keeps authorization,
deletion and citations intact."""
from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import upload

from smartdocs_ai.hybrid import BM25_CACHE, Bm25Index, route_query, rrf_fuse, tokenize

OUTBOX = ("Architecture decisions. ADR-014 decided that events are published through a transactional outbox: "
          "the orchestrator writes each event to an outbox table in the same transaction. ") * 3
RETENTION = ("Retention schedule. Audit logs are kept for one year in write once storage, and application logs "
             "are kept for thirty days. Payment records are kept for seven years. ") * 3
ONBOARDING = ("Vendor onboarding requires a registration form and a compliance review before activation. "
              "Suppliers handling personal data pass a privacy assessment. ") * 3


def add(client, name, text):
    r = upload(client, (name, text.encode(), "text/plain"))
    assert r.status_code == 200, r.text
    return r.json()["documents"][0]["document_id"]


def ask(client, query, **params):
    r = client.get("/ask", params={"query": query, "k": 3, **params})
    assert r.status_code == 200, r.text
    return r.json()


# --------------------------------------------------------------------------- routing


@pytest.mark.parametrize("query, strategy", [
    ("ADR-014", "keyword"),
    ("POL-DR-07 audit logs", "keyword"),
    ("AD102", "keyword"),
    ("max_top_k", "keyword"),
    ("quarterly-report.pdf", "keyword"),
    ('"transactional outbox"', "keyword"),
    ("Why do we publish events through an outbox?", "semantic"),
    ("How long are audit logs kept?", "semantic"),
    ("the backups are encrypted and replicated to a second zone in the region", "semantic"),
    ("What did ADR-014 decide?", "hybrid"),  # identifier inside a question
    ("How quickly must a SEV1 incident be acknowledged?", "hybrid"),
    ("Compare how long audit logs and application logs are kept", "hybrid"),  # comparative
    ("How long are payment records kept, and in which region are they stored?", "hybrid"),  # compound
    ("What is the retention period and who approves exceptions?", "hybrid"),
    ("How long do we keep payment records and backups?", "semantic"),  # one question, plain "and"
    ("vendor onboarding", "hybrid"),  # inconclusive: falls back to hybrid
    ("backup encryption replication availability zone region policy", "hybrid"),  # keyword list, not a sentence
    ("security", "hybrid"),
])
def test_queries_are_routed_by_their_features(query, strategy):
    decision = route_query(query)
    assert decision.strategy == strategy, decision
    assert decision.reason


def test_tokenizer_keeps_identifiers_whole_and_in_parts():
    assert tokenize("Policy POL-DR-07, the ADR-014 decision") == [
        "policy", "pol", "dr", "07", "pol-dr-07", "adr", "014", "adr-014", "decision"]


def test_rrf_scores_and_tie_order():
    fused = dict(rrf_fuse([["a", "b", "c"], ["c", "a"]], k=60))
    assert fused["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert fused["c"] == pytest.approx(1 / 63 + 1 / 61)
    assert fused["b"] == pytest.approx(1 / 62)
    assert [d for d, _ in rrf_fuse([["x"], ["y"]])] == ["x", "y"]  # equal scores keep first-seen order


def test_bm25_prefers_exact_identifiers_and_respects_the_document_scope():
    index = Bm25Index([
        ("c1", "d1", "ADR-014 decided the outbox"),
        ("c2", "d2", "ADR 011 chose PostgreSQL; ADR 019 tokenized cards. 014 pages."),
        ("c3", "d3", "Nothing relevant here at all"),
    ])
    hits = index.search("ADR-014", 10)
    assert hits[0][0] == "c1" and all(s > 0 for _, s in hits) and "c3" not in dict(hits)
    assert [c for c, _ in index.search("ADR-014", 10, document_ids=["d2", "d3"])] == ["c2"]
    assert index.search("ADR-014", 10, document_ids=[]) == []
    assert index.search("zebra", 10) == []


# --------------------------------------------------------------------------- end to end through /ask


@pytest.fixture
def corpus(client):
    return {"outbox": add(client, "payments.txt", OUTBOX), "retention": add(client, "retention.txt", RETENTION),
            "onboarding": add(client, "onboarding.txt", ONBOARDING)}


def test_keyword_route_finds_the_identifier_and_keeps_citation_fields(client, corpus, overrides):
    overrides.llm.answer = "Outbox [1]."
    body = ask(client, "ADR-014")
    assert body["trace"]["route"]["strategy"] == "keyword"
    top = body["source_documents"][0]
    assert top["metadata"]["document_id"] == corpus["outbox"]
    assert top["metadata"]["retrieval"] == {"strategy": "keyword", "keyword_rank": 1}
    assert isinstance(top["distance"], float) and 0 <= top["distance"] <= 2  # still a real cosine distance
    assert body["citations"] == [1] and top["metadata"]["matched_chunk_ids"]


def test_semantic_route_uses_dense_retrieval_only(client, corpus):
    body = ask(client, "How long are audit logs kept in storage?")
    assert body["trace"]["route"]["strategy"] == "semantic" and "keyword_hits" not in body["trace"]
    assert body["source_documents"][0]["metadata"]["document_id"] == corpus["retention"]
    assert "keyword_rank" not in body["source_documents"][0]["metadata"]["retrieval"]


def test_hybrid_route_fuses_both_rankings(client, corpus):
    body = ask(client, "What did ADR-014 decide about the outbox?")
    trace = body["trace"]
    assert trace["route"]["strategy"] == "hybrid" and trace["keyword_hits"] >= 1 and trace["dense_hits"] >= 1
    top = body["source_documents"][0]["metadata"]
    assert top["document_id"] == corpus["outbox"]
    assert top["retrieval"]["strategy"] == "hybrid" and {"dense_rank", "keyword_rank"} <= set(top["retrieval"])


def test_keyword_route_without_a_lexical_match_falls_back_to_dense(client, corpus, overrides):
    body = ask(client, "ZQ-9981")
    assert body["trace"]["route"]["strategy"] == "keyword"
    assert body["trace"]["route"]["fallback"].startswith("no keyword match")
    assert body["trace"]["retrieved"] > 0  # dense fallback found passages...
    # ...but none mentions the identifier, so the question is refused instead of answered (Phase 5).
    assert body["evidence"]["sufficient"] is False and "ZQ-9981" in body["evidence"]["reason"]
    assert body["source_documents"] == [] and overrides.llm.calls == []


def test_keyword_search_never_returns_another_members_document(client, login_as, overrides):
    alice, bob = login_as("alice@example.com"), login_as("bob@example.com")
    secret = add(alice, "alice.txt", "Project QX-7731 budget is confidential. " * 5)
    mine = add(bob, "bob.txt", "Bob notes about cables and harbours. " * 5)
    for query in ("QX-7731", "What is the QX-7731 budget?"):  # keyword and hybrid routes
        body = ask(bob, query)
        assert {sd["metadata"]["document_id"] for sd in body["source_documents"]} <= {mine}
        assert "QX-7731" not in overrides.llm.last_prompt.split("Question:")[0] if overrides.llm.calls else True
    assert ask(alice, "QX-7731")["source_documents"][0]["metadata"]["document_id"] == secret


def test_scoped_questions_stay_in_scope_for_keyword_search(client, corpus):
    body = ask(client, "ADR-014", document_id=corpus["retention"])
    assert {sd["metadata"]["document_id"] for sd in body["source_documents"]} <= {corpus["retention"]}


def test_deleted_documents_leave_the_keyword_index(client, corpus):
    before = BM25_CACHE.builds
    assert ask(client, "ADR-014")["source_documents"][0]["metadata"]["document_id"] == corpus["outbox"]
    ask(client, "ADR-014")
    assert BM25_CACHE.builds == before + 1  # unchanged corpus: the index is reused
    assert client.delete(f"/documents/{corpus['outbox']}").status_code == 200
    body = ask(client, "ADR-014")
    assert corpus["outbox"] not in {sd["metadata"]["document_id"] for sd in body["source_documents"]}
    assert BM25_CACHE.builds == before + 2  # rebuilt after the deletion


def test_configured_strategy_overrides_routing(client, corpus, settings):
    from smartdocs_ai import main
    from smartdocs_ai.config import get_settings
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, retrieval_strategy="semantic")
    body = ask(client, "ADR-014")
    assert body["trace"]["route"]["strategy"] == "semantic" and "configured" in body["trace"]["route"]["reason"]


def test_distances_for_keyword_hits_match_the_vector_index(client, corpus, index, embedder):
    """A keyword-only hit reports the same cosine distance the vector search would."""
    q = embedder.embed_query("ADR-014 outbox")
    dense = index.query(q, k=5, tenant_id="default")
    computed = index.distances(q, [h.chunk_id for h in dense])
    for h in dense:
        assert computed[h.chunk_id] == pytest.approx(h.distance, abs=1e-4)
