"""Phase 5: query orchestration - deterministic intent detection, a retrieval plan per intent,
clarification, the evidence check, authorization and citations."""
from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import make_pdf, upload

from smartdocs_ai.orchestration import INSUFFICIENT_EVIDENCE_ANSWER, DocRef, detect_intent

RUNBOOK = """# Incident runbook

## Severity
A severity one incident is acknowledged within five minutes by the on-call engineer.

## Roles
The incident commander leads the response and delegates the work to the operations lead.

## Escalation
Unacknowledged pages escalate to the secondary engineer after ten minutes.

## Postmortem
Every severity one incident gets a written postmortem within five business days.
"""
POLICY = """# Retention policy POL-DR-07

## Schedule
Audit logs are retained for one year in write once storage. Application logs are retained for thirty days.

## Deletion
Customer deletion requests are completed within thirty days of identity verification.

## Exceptions
Exceptions are approved by the data protection officer and reviewed every year.
"""
ARCH = """# Payment architecture

## Outbox
ADR-014 decided that the orchestrator publishes events through a transactional outbox to the message broker.

## Ledger
The ledger stores journal records; when the ledger is down the orchestrator stops capturing payments and declares a severity one incident.
"""
DOCS = [DocRef("d1", "retention-policy.md"), DocRef("d2", "incident-runbook.md"), DocRef("d3", "payments.md")]


def add(client, name, text, mime="text/markdown"):
    r = upload(client, (name, text if isinstance(text, bytes) else text.encode(), mime))
    assert r.status_code == 200, r.text
    return r.json()["documents"][0]["document_id"]


def ask(client, query, **params):
    r = client.get("/ask", params={"query": query, "k": 3, **params})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def settings(settings):
    # The real evidence thresholds, not the legacy-suite setting from conftest.
    return replace(settings, evidence_max_distance=0.65, evidence_min_term_coverage=0.34)


@pytest.fixture
def corpus(client):
    return {"runbook": add(client, "incident-runbook.md", RUNBOOK), "policy": add(client, "retention-policy.md", POLICY),
            "arch": add(client, "payments.md", ARCH)}


def doc_ids(body):
    return {sd["metadata"]["document_id"] for sd in body["source_documents"]}


# --------------------------------------------------------------------------- intent detection (pure)


@pytest.mark.parametrize("query, intent", [
    ("How long are audit logs kept?", "factual"),
    ("security", "factual"),
    ("What is NIST?", "factual"),  # a plain acronym is not an exact-match identifier
    ("What did ADR-014 decide?", "identifier"),
    ("POL-DR-07", "identifier"),
    ("Summarize retention-policy.md", "summary"),
    ("Give me an overview of the retention schedule", "summary"),
    ("What is this document about?", "ambiguous"),
    ("Summarize the document", "ambiguous"),
    ("Compare retention-policy.md and incident-runbook.md", "comparison"),
    ("What is the difference between audit logs and application logs?", "comparison"),
    ("audit logs vs application logs", "comparison"),
    ("compare them", "ambiguous"),
    ("How does the outbox relate to the message broker?", "relationship"),
    ("What is the impact of ledger outages on payments?", "relationship"),
    ("explain this", "ambiguous"),
    ("tell me more", "ambiguous"),
])
def test_intents(query, intent):
    assert detect_intent(query, DOCS).intent == intent


def test_subjects_documents_and_options_are_extracted():
    d = detect_intent("What is the difference between audit logs and application logs?", DOCS)
    assert d.subjects == ["audit logs", "application logs"]
    d = detect_intent("Compare retention-policy.md and incident-runbook.md", DOCS)
    assert {x.filename for x in d.documents} == {"retention-policy.md", "incident-runbook.md"}
    d = detect_intent("Summarize the document", DOCS)
    assert [o["document_ids"] for o in d.clarification["options"]] == [["d1"], ["d2"], ["d3"], []]  # last: all of them
    assert detect_intent("Summarize the document", DOCS[:1]).intent == "summary"  # only one candidate
    assert detect_intent("Summarize this", DOCS, scoped=[DOCS[2]]).documents == [DOCS[2]]  # picked in the composer
    assert detect_intent("explain this", []).intent == "factual"  # nothing to clarify against


# --------------------------------------------------------------------------- plans end to end


def test_factual_questions_get_a_concise_grounded_answer(client, corpus, overrides):
    overrides.llm.answer = "One year [1]."
    body = ask(client, "How long are audit logs retained?")
    assert body["intent"]["type"] == "factual" and body["evidence"]["sufficient"] is True
    assert corpus["policy"] in doc_ids(body) and body["citations"] == [1]
    assert "Be concise" in overrides.llm.last_prompt


def test_identifier_lookups_put_exact_matches_first(client, corpus, overrides):
    body = ask(client, "What did ADR-014 decide?")
    assert body["intent"]["type"] == "identifier" and body["evidence"]["identifiers_found"] == ["ADR-014"]
    assert "ADR-014" in body["source_documents"][0]["content"]
    assert "ADR-014" in overrides.llm.last_prompt.split("Question:")[1]


def test_identifier_that_no_document_mentions_is_refused_without_the_model(client, corpus, overrides):
    body = ask(client, "What does ADR-099 say?")
    assert body["answer"] == INSUFFICIENT_EVIDENCE_ANSWER and "ADR-099" in body["evidence"]["reason"]
    assert body["source_documents"] == [] and body["citations"] == [] and overrides.llm.calls == []


def test_document_summaries_use_the_whole_document(client, corpus, overrides):
    body = ask(client, "Summarize incident-runbook.md")
    assert body["intent"]["type"] == "summary" and body["trace"]["route"]["strategy"] == "document_overview"
    assert doc_ids(body) == {corpus["runbook"]}
    sections = {sd["metadata"]["section_title"] for sd in body["source_documents"]}
    assert len(sections) >= 3  # spread over the document, not the few passages most like "summarize"
    assert all(sd["metadata"]["context"] in ("parent", "window") for sd in body["source_documents"])
    assert "Summarize incident-runbook.md" in overrides.llm.last_prompt


def test_ambiguous_summary_asks_which_document(client, corpus, overrides):
    body = ask(client, "Summarize the document")
    assert body["intent"]["type"] == "ambiguous" and body["clarification"]["question"].startswith("Which document")
    options = {o["label"]: o for o in body["clarification"]["options"]}
    assert set(options) == {"incident-runbook.md", "retention-policy.md", "payments.md", "All 3 documents"}
    assert options["payments.md"]["document_ids"] == [corpus["arch"]]
    assert body["answer"] == body["clarification"]["question"] and overrides.llm.calls == []
    # Choosing an option answers it.
    chosen = ask(client, options["payments.md"]["query"], document_id=corpus["arch"])
    assert chosen["intent"]["type"] == "summary" and doc_ids(chosen) == {corpus["arch"]}


def test_comparisons_bring_evidence_from_every_document(client, corpus, overrides):
    body = ask(client, "Compare retention-policy.md and incident-runbook.md")
    assert body["intent"]["type"] == "comparison"
    assert doc_ids(body) == {corpus["policy"], corpus["runbook"]}
    assert "Compare" in overrides.llm.last_prompt.split("Question:")[1]
    topic = ask(client, "What is the difference between audit log retention and incident escalation?")
    assert topic["intent"]["type"] == "comparison" and topic["trace"]["sub_queries"]
    assert {corpus["policy"], corpus["runbook"]} <= doc_ids(topic)


def test_relationship_questions_connect_sections_across_documents(client, corpus, overrides):
    body = ask(client, "How does a ledger outage relate to severity one incident response?")
    assert body["intent"]["type"] == "relationship" and body["intent"]["subjects"]
    assert {corpus["arch"], corpus["runbook"]} <= doc_ids(body)
    assert "connected" in overrides.llm.last_prompt.split("Question:")[1]
    for sd in body["source_documents"]:  # distances are to the question, not to a sub-query
        assert 0 <= sd["distance"] <= 2


def test_questions_outside_the_documents_are_refused(client, corpus, overrides):
    body = ask(client, "What is the parental leave policy for warehouse staff?")
    assert body["evidence"]["sufficient"] is False and body["answer"] == INSUFFICIENT_EVIDENCE_ANSWER
    assert body["source_documents"] == [] and overrides.llm.calls == []
    kept = body["trace"]["evidence"]  # kept in the query history too
    assert (kept["sufficient"], kept["reason"]) == (False, body["evidence"]["reason"])


def test_vague_questions_ask_for_clarification(client, corpus, overrides):
    body = ask(client, "explain this")
    assert body["clarification"]["question"].startswith("What would you like to know")
    assert overrides.llm.calls == [] and body["source_documents"] == []


# --------------------------------------------------------------------------- authorization and citations


def test_summaries_and_options_only_involve_readable_documents(client, login_as, overrides):
    alice, bob = login_as("alice@example.com"), login_as("bob@example.com")
    add(alice, "alice-secret.md", "# Secret\n\nProject BLUEBIRD acquisition terms are confidential. " * 3)
    mine = add(bob, "bob-notes.md", "# Notes\n\nHarbour cable inspection notes and corrosion findings. " * 3)
    body = ask(bob, "Summarize alice-secret.md")
    assert corpus_free(body, "BLUEBIRD", overrides) and doc_ids(body) <= {mine}
    add(bob, "bob-more.md", "# More\n\nCable repair schedule for the harbour. " * 3)
    options = ask(bob, "Summarize the document")["clarification"]["options"]
    assert {o["label"] for o in options} == {"bob-notes.md", "bob-more.md", "All 2 documents"}  # only readable ones


def corpus_free(body, secret, overrides):
    prompt = overrides.llm.last_prompt.split("Question:")[0] if overrides.llm.calls else ""
    return secret not in prompt and all(secret not in sd["content"] for sd in body["source_documents"])


def test_pdf_summary_cites_the_right_pages(client, overrides):
    words = {1: "one", 2: "two", 3: "three"}
    pdf = make_pdf([f"Chapter {w}: " + f"this chapter {w} section describes supplier rules in detail. " * 6
                    for w in words.values()])
    doc = add(client, "handbook.pdf", pdf, "application/pdf")
    body = ask(client, "Summarize handbook.pdf")
    assert doc_ids(body) == {doc} and body["source_documents"]
    cited_pages = set()
    for sd in body["source_documents"]:
        first = sd["metadata"]["page"]
        last = sd["metadata"].get("page_end", first)
        cited_pages |= set(range(first, last + 1))
        for page, w in words.items():  # every page whose text the excerpt contains is inside its cited range
            if f"chapter {w} section" in sd["content"]:
                assert first <= page <= last, (page, first, last)
    assert cited_pages == {1, 2, 3}  # the summary draws on the whole document
