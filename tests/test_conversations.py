"""Chat conversations: follow-ups understood from earlier turns, clarification when there is nothing
to resolve against, multi-part questions, answer-length requests, and private, access-checked history."""
from __future__ import annotations

from conftest import upload

from smartdocs_ai.conversation import answer_style, resolve_follow_up, split_question, Turn

INTEGRATIONS = """# Integration catalog

## Card payments
Interface INT-004 carries card payments from the Billing Service to the Payment Gateway. The Revenue Systems Team owns INT-004. The vendor is PayStream.

## Notifications
Interface INT-005 sends customer notifications through SendWave. The Customer Success Team owns INT-005.
"""
PRIVACY = """# Privacy standard

## Retention
Vehicle location data is kept for 90 days and then anonymised. Order records are kept for 7 years.
"""
SLA = """# Service levels

## Gold tier
Gold customers are guaranteed 99.95% monthly availability of the customer portal.
"""


def add(client, name, text):
    r = upload(client, (name, text.encode(), "text/markdown"))
    assert r.status_code == 200, r.text
    return r.json()["documents"][0]["document_id"]


def ask(client, query, **params):
    r = client.get("/ask", params={"query": query, "k": 4, **params})
    assert r.status_code == 200, r.text
    return r.json()


def corpus(client):
    return {"integrations": add(client, "integrations.md", INTEGRATIONS), "privacy": add(client, "privacy.md", PRIVACY),
            "sla": add(client, "sla.md", SLA)}


# --------------------------------------------------------------------------- rules (pure)


def test_follow_up_rules():
    h = [Turn("What is interface INT-004?", "What is interface INT-004?", "Card payments [1].", ["d1", "d2"])]
    more = resolve_follow_up("can you give me a more detailed answer for this", h)
    assert (more.resolved_query, more.method, more.document_ids) == ("What is interface INT-004?", "rule", ["d1", "d2"])
    assert "detailed" in more.style
    both = resolve_follow_up("can you summarize both the documents in 200 words", h)
    assert both.document_ids == ["d1", "d2"] and both.style == "Write about 200 words, no more."
    assert resolve_follow_up("who owns it?", h).resolved_query == "who owns it? (interface INT-004)"
    # The rule fallback for a substitution never carries the old identifier into the new search.
    assert "INT-004" not in resolve_follow_up("what about INT-005?", h).resolved_query
    assert resolve_follow_up("How long is location data kept?", h).method == "none"  # a new question
    assert answer_style("Explain it briefly") == "Answer briefly, in one or two sentences."


def test_multi_part_questions_are_split_with_their_context():
    parts = split_question("We are onboarding a new Gold customer. What availability do they get, how long is "
                           "location data kept, and which vendor processes their card payments?")
    # The leading statement goes only to the part with no subject of its own.
    assert parts == ["We are onboarding a new Gold customer. What availability do they get",
                     "how long is location data kept", "which vendor processes their card payments"]
    assert split_question("Who must be told about a breach, and how fast?") == []  # one question, not two
    assert split_question("What is interface INT-004, who owns it and which vendor provides it?")[1].endswith("(interface INT-004 owns)")


# --------------------------------------------------------------------------- through /ask


def test_follow_ups_in_a_conversation_use_the_earlier_turns(client, overrides):
    docs = corpus(client)
    overrides.llm.answer = "INT-004 carries card payments [1]."
    first = ask(client, "What is interface INT-004?", new_conversation="true")
    conv = first["conversation_id"]
    assert conv and first["follow_up"] is None

    more = ask(client, "can you give me a more detailed answer for this", conversation_id=conv)
    assert more["conversation_id"] == conv
    assert more["follow_up"]["method"] == "rule" and more["follow_up"]["resolved_query"] == "What is interface INT-004?"
    prompt = overrides.llm.last_prompt
    assert "Conversation so far" in prompt and "User: What is interface INT-004?" in prompt
    assert "Give a detailed, complete answer" in prompt and "Be concise" not in prompt
    assert any(sd["metadata"]["document_id"] == docs["integrations"] for sd in more["source_documents"])


def test_summarize_both_documents_follows_the_previous_answer(client, overrides):
    docs = corpus(client)
    overrides.llm.answer = "Payments are on INT-004 [1][2] and location data is kept 90 days [3][4]."
    first = ask(client, "Who owns INT-004 and how long is vehicle location data kept?", new_conversation="true")
    cited = {first["source_documents"][r - 1]["metadata"]["document_id"] for r in first["citations"]}
    assert {docs["integrations"], docs["privacy"]} <= cited
    summary = ask(client, "can you summarize both the documents in 200 words", conversation_id=first["conversation_id"])
    assert summary["intent"]["type"] == "summary"
    assert {d["id"] for d in summary["trace"]["intent"]["documents"]} == cited
    assert "Write about 200 words, no more." in overrides.llm.last_prompt


def test_references_without_a_conversation_ask_for_clarification(client, overrides):
    corpus(client)
    both = ask(client, "can you summarize both the documents in 200 words")
    assert both["intent"]["type"] == "ambiguous" and both["clarification"]["question"].startswith("Which documents")
    it = ask(client, "who owns it?")
    assert it["clarification"]["question"].startswith("What does “it” refer to?")
    assert overrides.llm.calls == []


def test_multi_part_question_retrieves_for_every_part(client):
    docs = corpus(client)
    body = ask(client, "We are onboarding a Gold customer. What availability do they get, how long is vehicle "
                       "location data kept, and which vendor processes card payments?")
    assert len(body["trace"]["sub_queries"]) == 3
    assert set(docs.values()) <= {sd["metadata"]["document_id"] for sd in body["source_documents"]}


def test_substitution_follow_ups_are_rewritten_by_the_model(client, overrides):
    corpus(client)
    overrides.llm.answer = "The Revenue Systems Team owns INT-004 [1]."
    first = ask(client, "Who owns INT-004?", new_conversation="true")
    overrides.llm.answer = "Who owns INT-005?"  # the rewrite call returns the standalone question
    follow = ask(client, "what about INT-005?", conversation_id=first["conversation_id"])
    assert follow["follow_up"]["method"] == "llm" and follow["follow_up"]["resolved_query"] == "Who owns INT-005?"
    assert len(overrides.llm.calls) == 3  # first answer, the rewrite, the follow-up answer


# --------------------------------------------------------------------------- history


def test_conversations_are_listed_reopened_renamed_and_deleted(client, overrides):
    docs = corpus(client)
    first = ask(client, "How long is vehicle location data kept?", new_conversation="true")
    conv = first["conversation_id"]
    ask(client, "and order records?", conversation_id=conv)
    listed = client.get("/conversations").json()
    assert listed["total"] == 1 and listed["conversations"][0]["turn_count"] == 2
    assert listed["conversations"][0]["title"] == "How long is vehicle location data kept?"

    detail = client.get(f"/conversations/{conv}").json()
    assert [t["query"] for t in detail["turns"]] == ["How long is vehicle location data kept?", "and order records?"]
    src = detail["turns"][0]["source_documents"][0]
    assert src["content"] and src["metadata"]["document_id"] == docs["privacy"]

    # A deleted document's passage is not shown again from history.
    assert client.delete(f"/documents/{docs['privacy']}").status_code == 200
    again = client.get(f"/conversations/{conv}").json()["turns"][0]["source_documents"][0]
    assert again["content"] == "" and again["metadata"]["unavailable"] is True

    assert client.patch(f"/conversations/{conv}", json={"title": "Retention"}).json()["title"] == "Retention"
    assert client.delete(f"/conversations/{conv}").status_code == 204
    assert client.get(f"/conversations/{conv}").status_code == 404
    assert client.get("/queries").json()["total"] == 0  # its turns left the query history too


def test_conversations_are_private(client, login_as):
    corpus(client)
    conv = ask(client, "How long is vehicle location data kept?", new_conversation="true")["conversation_id"]
    other = login_as("other@example.com")
    assert other.get(f"/conversations/{conv}").status_code == 404
    assert other.get("/ask", params={"query": "and order records?", "conversation_id": conv}).status_code == 404
    assert other.get("/conversations").json()["total"] == 0


# --------------------------------------------------------------------------- open-ended chats


RUNBOOK = "# Incident response runbook\n\nA SEV1 incident must be acknowledged within 10 minutes.\n"
CHANGES = "# Change and release procedure\n\nThe change advisory board meets every Tuesday.\n"


def test_documents_named_by_title_are_summarized_together(client):
    runbook, changes = add(client, "Incident_Response_Runbook.md", RUNBOOK), add(client, "Change_and_Release_Procedure.md", CHANGES)
    body = ask(client, "summarize the incident response runbook and the change and release procedure")
    assert body["intent"]["type"] == "summary"
    assert {d["id"] for d in body["trace"]["intent"]["documents"]} == {runbook, changes}


def test_both_of_them_means_the_documents_of_the_last_turns(client, overrides):
    runbook, changes = add(client, "Incident_Response_Runbook.md", RUNBOOK), add(client, "Change_and_Release_Procedure.md", CHANGES)
    overrides.llm.answer = "A summary [1]."
    conv = ask(client, "summarize the incident response runbook", new_conversation="true")["conversation_id"]
    ask(client, "summarize the change and release procedure", conversation_id=conv)
    both = ask(client, "now summarize both of them together", conversation_id=conv)
    assert {d["id"] for d in both["trace"]["intent"]["documents"]} == {runbook, changes}


def test_a_mistyped_question_does_not_change_the_next_one(client):
    docs = corpus(client)
    conv = ask(client, "asdf colour of the moon cheese", new_conversation="true")["conversation_id"]
    body = ask(client, "how long is it kept, the vehicle location data?", conversation_id=conv)
    assert body["follow_up"] is None  # the refused turn is not context
    assert any(sd["metadata"]["document_id"] == docs["privacy"] for sd in body["source_documents"])


def test_one_chat_can_move_between_domains(client):
    docs = corpus(client)
    conv = ask(client, "Who owns INT-004?", new_conversation="true")["conversation_id"]
    body = ask(client, "What do the documents say about vehicle location data retention?", conversation_id=conv)
    assert body["follow_up"] is None  # its own subject: a new question, not about the previous answer's document
    assert any(sd["metadata"]["document_id"] == docs["privacy"] for sd in body["source_documents"])


def test_a_follow_up_reading_that_finds_nothing_is_answered_as_typed(client, overrides, monkeypatch, settings):
    from dataclasses import replace

    from smartdocs_ai import main, orchestration
    from smartdocs_ai.config import get_settings
    from smartdocs_ai.conversation import FollowUp

    # The evidence check's distance leg is off for legacy suites; on here, so "no evidence" can happen.
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, evidence_max_distance=0.0)
    docs = corpus(client)
    conv = ask(client, "Who owns INT-004?", new_conversation="true")["conversation_id"]
    # Force a misleading interpretation: carry the chat to a subject nothing in the documents covers.
    monkeypatch.setattr(orchestration, "resolve_follow_up",
                        lambda q, h, llm=None: FollowUp("zebra quasar nebula", "rule", "forced", [], None) if h else FollowUp(q))
    body = ask(client, "and how long is vehicle location data kept?", conversation_id=conv)
    assert body["trace"]["follow_up_discarded"]["resolved_query"] == "zebra quasar nebula"
    assert any(sd["metadata"]["document_id"] == docs["privacy"] for sd in body["source_documents"])


def test_summarize_all_the_documents_covers_every_document_in_scope(client, overrides):
    docs = corpus(client)
    overrides.llm.answer = "Summary [1][2][3]."
    body = ask(client, "Summarize all the documents in 300 words?")
    assert body["intent"]["type"] == "summary"
    assert {d["id"] for d in body["trace"]["intent"]["documents"]} == set(docs.values())
    assert "Write about 300 words, no more." in overrides.llm.last_prompt
    assert set(docs.values()) <= {sd["metadata"]["document_id"] for sd in body["source_documents"]}


def test_a_reply_to_a_clarifying_question_completes_it(client, overrides):
    docs = corpus(client)
    conv = ask(client, "Summarize the document", new_conversation="true")
    assert conv["clarification"] is not None and any(o["label"].startswith("All 3") for o in conv["clarification"]["options"])
    reply = ask(client, "all documents", conversation_id=conv["conversation_id"])
    assert reply["follow_up"]["reason"] == "answers the clarifying question"
    assert reply["intent"]["type"] == "summary"
    assert {d["id"] for d in reply["trace"]["intent"]["documents"]} == set(docs.values())
