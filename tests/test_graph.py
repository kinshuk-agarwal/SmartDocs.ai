"""Phase 6: GraphRAG - evidence-backed extraction, entity resolution, storage, authorized graph
retrieval, grounded answers and fallback."""
from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import make_pdf, upload
from sqlalchemy import func, select

from smartdocs_ai import main
from smartdocs_ai.config import get_settings
from smartdocs_ai.db.models import Chunk, GraphEntity, GraphRelation, GraphRelationEvidence, IngestionStage
from smartdocs_ai.graph import acronym_definitions, extract, normalize

CHECKOUT = """# Checkout architecture

## Dependencies
The Checkout Service depends on the Payment Gateway. The Checkout Service integrates with the Inventory API.

## Notes
The Inventory API does not depend on the Pricing Service.
"""
PAYMENTS_PAGES = [
    "Payments overview. The Payment Gateway uses the Fraud Engine for every card payment.",
    "Ownership. The Payment Gateway is managed by the Payments Team. Site Reliability Engineering (SRE) operates the Kubernetes Platform.",
]
TEAMS = """# Teams

## Structure
The Payments Team belongs to the Finance Engineering Department. SRE manages the on-call rotation.
"""


def relations(text):
    return {(r.source, r.relation, r.target) for r in extract(text).relations}


def ask(client, query, k=3, **params):
    r = client.get("/ask", params={"query": query, "k": k, **params})
    assert r.status_code == 200, r.text
    return r.json()


def add(client, name, content, mime="text/markdown"):
    r = upload(client, (name, content if isinstance(content, bytes) else content.encode(), mime))
    assert r.status_code == 200, r.text
    return r.json()["documents"][0]["document_id"]


# --------------------------------------------------------------------------- extraction (pure)


@pytest.mark.parametrize("sentence, expected", [
    ("The Checkout Service depends on the Payment Gateway.", ("Checkout Service", "depends_on", "Payment Gateway")),
    ("The Checkout Service integrates with the Inventory API.", ("Checkout Service", "integrates_with", "Inventory API")),
    ("The Payments Team manages the Payment Gateway.", ("Payments Team", "manages", "Payment Gateway")),
    ("The Payment Gateway is managed by the Payments Team.", ("Payments Team", "manages", "Payment Gateway")),
    ("The ledger service stores journal records in a PostgreSQL cluster.", ("ledger service", "uses", "PostgreSQL cluster")),
    ("The Payments Team belongs to the Finance Engineering Department.", ("Payments Team", "belongs_to", "Finance Engineering Department")),
    ("The orchestrator stops capturing payments and declares a SEV1 incident.", ("orchestrator", "triggers", "SEV1 incident")),
    ("If the ledger database is unavailable, the orchestrator stops capturing payments.", ("orchestrator", "depends_on", "ledger database")),
    ("The orchestrator publishes each event to the message broker.", ("orchestrator", "integrates_with", "message broker")),
])
def test_stated_relations_are_extracted(sentence, expected):
    assert expected in relations(sentence)


@pytest.mark.parametrize("sentence", [
    "The Inventory API does not depend on the Pricing Service.",  # negated
    "The orchestrator never calls a payment provider directly.",
    "The Checkout Service and the Payment Gateway were reviewed in March.",  # co-occurrence is not a relation
    "The Checkout Service team met the Payment Gateway team.",
    "Unlike the Checkout Service, the Payment Gateway is written in Go.",
])
def test_no_relation_without_an_explicit_statement(sentence):
    assert relations(sentence) == set()


def test_normalization_and_abbreviations():
    assert normalize("the Payment Gateways") == normalize("payment-gateway") == "payment gateway"
    assert acronym_definitions("Site Reliability Engineering (SRE) runs it.") == {"site reliability engineering": "sre"}
    assert acronym_definitions("SRE (Site Reliability Engineering) runs it.") == {"site reliability engineering": "sre"}
    assert acronym_definitions("Some Random Words (XYZ) here.") == {}  # initials must match


# --------------------------------------------------------------------------- storage and resolution


@pytest.fixture
def corpus(client):
    return {
        "checkout": add(client, "checkout.md", CHECKOUT),
        "payments": add(client, "payments.pdf", make_pdf(PAYMENTS_PAGES), "application/pdf"),
        "teams": add(client, "teams.md", TEAMS),
    }


def test_graph_is_stored_with_document_page_and_sentence(client, corpus, session_factory):
    with session_factory() as s:
        ev = s.execute(
            select(GraphRelationEvidence.document_id, GraphRelationEvidence.page, GraphRelationEvidence.sentence)
            .join(GraphRelation, GraphRelation.id == GraphRelationEvidence.relation_id)
            .where(GraphRelation.relation == "manages")
            .where(GraphRelationEvidence.sentence.like("%managed by the Payments Team%"))).one()
        assert ev.document_id == corpus["payments"] and ev.page == 2
        stage = s.scalars(select(IngestionStage).where(IngestionStage.stage == "persist_chunks")).first()
        assert "graph" in (stage.details or {})
        # The negated sentence produced no relation.
        assert not s.scalar(select(func.count()).select_from(GraphRelationEvidence)
                            .where(GraphRelationEvidence.sentence.like("%does not depend%")))


def test_entities_are_resolved_across_documents_and_abbreviations(client, corpus, session_factory):
    with session_factory() as s:
        gateway = s.scalars(select(GraphEntity).where(GraphEntity.key == "payment gateway")).all()
        assert len(gateway) == 1  # one entity, mentioned in checkout.md and payments.pdf
        sre = s.scalars(select(GraphEntity).where(GraphEntity.key == "site reliability engineering")).one()
        assert "sre" in sre.aliases
        assert not s.scalars(select(GraphEntity).where(GraphEntity.key == "sre")).all()
        # "SRE manages the on-call rotation" (teams.md) attaches to the same entity.
        rel = s.scalars(select(GraphRelation).where(GraphRelation.source_id == sre.id)).all()
        assert {r.relation for r in rel} == {"manages"} and len(rel) == 2


# --------------------------------------------------------------------------- graph retrieval through /ask


def test_multi_hop_question_is_answered_from_graph_facts_with_citations(client, corpus, overrides):
    overrides.llm.answer = "Via the Payment Gateway [1], which the Payments Team manages [2]."
    body = ask(client, "How is the Checkout Service connected to the Payments Team?")
    graph = body["graph"]
    assert graph["used"] is True, graph
    assert ["Checkout Service", "Payment Gateway", "Payments Team"] in graph["paths"]
    facts = {(f["source"], f["relation"], f["target"]): f for f in graph["facts"]}
    assert ("Checkout Service", "depends_on", "Payment Gateway") in facts
    owned = facts[("Payments Team", "manages", "Payment Gateway")]
    assert owned["filename"] == "payments.pdf" and owned["page"] == 2 and "managed by" in owned["sentence"]
    # Both documents on the path are cited sources; the PDF passage keeps its page.
    by_doc = {sd["metadata"]["document_id"]: sd for sd in body["source_documents"]}
    assert {corpus["checkout"], corpus["payments"]} <= set(by_doc)
    assert by_doc[corpus["payments"]]["metadata"]["page"] == 2
    # The model sees every fact with the number of the excerpt that states it.
    prompt = overrides.llm.last_prompt
    assert "Relations stated in the documents" in prompt
    rank = next(sd["rank"] for sd in body["source_documents"] if sd["metadata"]["document_id"] == corpus["payments"])
    assert f"Payments Team manages Payment Gateway [{rank}]" in prompt
    assert body["citations"] == [1, 2] and body["evidence"]["sufficient"] is True


def test_three_hop_path_across_three_documents(client, corpus):
    body = ask(client, "What is the relationship between the Checkout Service and the Finance Engineering Department?")
    assert body["graph"]["used"] and ["Checkout Service", "Payment Gateway", "Payments Team",
                                      "Finance Engineering Department"] in body["graph"]["paths"]
    assert {corpus["checkout"], corpus["payments"], corpus["teams"]} <= {
        sd["metadata"]["document_id"] for sd in body["source_documents"]}


def test_questions_naming_two_connected_entities_use_the_graph(client, corpus):
    body = ask(client, "Does the Checkout Service need the Payment Gateway?")
    assert body["intent"]["type"] == "factual" and body["graph"]["used"] is True


def test_ordinary_questions_do_not_touch_the_graph(client, corpus):
    body = ask(client, "What does the fraud engine check?")
    assert body["graph"] is None and "graph" not in body["trace"]


def test_entities_named_without_any_stated_relation_between_them_fall_back(client, corpus):
    # The Pricing Service appears only in a negated sentence: it is a known entity with no relation,
    # so the question names two entities that no path connects - not a question about one of them.
    body = ask(client, "How does the Inventory API relate to the Pricing Service?")
    graph = body["graph"]
    assert graph["used"] is False and graph["facts"] == [] and "no path" in graph["reason"]
    assert {e["name"] for e in graph["entities"]} == {"Inventory API", "Pricing Service"}


def test_evidence_sentence_excludes_the_heading_above_it():
    assert relations("## Teams\nThe Payments Team belongs to the Finance Engineering Department.") == {
        ("Payments Team", "belongs_to", "Finance Engineering Department")}
    assert all(not r.sentence.startswith("#") for r in extract("## Teams\nThe Payments Team uses PagerDuty.").relations)


def test_evidence_page_is_exact_when_a_short_page_is_merged_into_its_neighbour(client, settings, session_factory):
    # A large minimum passage size merges the two short PDF pages into one chunk spanning pages 1-2.
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, child_min_tokens=200, child_chunk_tokens=400)
    add(client, "merged.pdf", make_pdf(PAYMENTS_PAGES), "application/pdf")
    with session_factory() as s:
        assert s.scalar(select(func.max(Chunk.page_end))) == 2 and s.scalar(select(func.count()).select_from(Chunk)) == 1
        pages = dict(s.execute(select(GraphRelation.relation, GraphRelationEvidence.page)
                               .join(GraphRelationEvidence, GraphRelationEvidence.relation_id == GraphRelation.id)).all())
    assert (pages["uses"], pages["manages"]) == (1, 2), pages  # page 1: "uses the Fraud Engine"; page 2: "managed by"


def test_relationship_without_graph_evidence_falls_back_to_hybrid_retrieval(client, corpus, overrides):
    body = ask(client, "How does the coffee machine relate to the office plants?")
    assert body["graph"]["used"] is False and body["graph"]["facts"] == []
    assert body["intent"]["type"] == "relationship" and body["trace"]["route"]["strategy"] in ("semantic", "hybrid")


def test_graph_facts_respect_document_authorization(client, login_as, overrides):
    alice, bob = login_as("alice@example.com"), login_as("bob@example.com")
    add(alice, "alice.md", "# Secret\n\nThe Bluebird Service depends on the Falcon Gateway.\n")
    add(bob, "bob.md", "# Bob\n\nThe Harbour Service uses the Cable Registry.\n")
    rel = ask(bob, "How is the Bluebird Service connected to the Falcon Gateway?")
    assert rel["graph"]["used"] is False and rel["graph"]["facts"] == [] and rel["graph"]["entities"] == []
    # A non-relationship question naming entities that exist only in Alice's document reveals nothing.
    plain = ask(bob, "Does the Bluebird Service need the Falcon Gateway?")
    assert plain["graph"] is None and "graph" not in plain["trace"]
    assert all("Falcon" not in sd["content"] for sd in plain["source_documents"] + rel["source_documents"])
    assert ask(alice, "How is the Bluebird Service connected to the Falcon Gateway?")["graph"]["used"] is True


def test_deleting_a_document_removes_its_graph_facts(client, corpus, session_factory):
    assert client.delete(f"/documents/{corpus['payments']}").status_code == 200
    body = ask(client, "How is the Checkout Service connected to the Payments Team?")
    assert all(f["filename"] != "payments.pdf" for f in body["graph"]["facts"])
    with session_factory() as s:
        assert not s.scalar(select(func.count()).select_from(GraphRelationEvidence)
                            .where(GraphRelationEvidence.document_id == corpus["payments"]))
        assert not s.scalars(select(GraphEntity).where(GraphEntity.key == "fraud engine")).all()  # pruned


def test_reindexing_does_not_duplicate_evidence(client, corpus, session_factory):
    def count():
        with session_factory() as s:
            return s.scalar(select(func.count()).select_from(GraphRelationEvidence))
    before = count()
    assert client.post(f"/documents/{corpus['checkout']}/reindex").status_code == 200
    assert count() == before
