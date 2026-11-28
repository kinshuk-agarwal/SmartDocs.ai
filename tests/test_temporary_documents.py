"""Temporary uploads: purged with everything derived from them when their sign-in session ends,
without touching permanent documents, other sessions or other users."""
from __future__ import annotations

from datetime import timedelta

from conftest import PASSWORD, make_member, signed_in
from sqlalchemy import func, select

from smartdocs_ai.db.base import utcnow
from smartdocs_ai.db.models import (
    AuthSession, Chunk, Document, DocumentExtraction, DocumentVersion, GraphMention, GraphRelationEvidence,
    ParentChunk, User,
)

GRAPH_TEXT = "# Notes\n\nThe Alpha Service depends on the Beta Gateway. Rotate the alpha keys monthly.\n"


def add(client, name: str, text: str, temporary: bool = False) -> dict:
    r = client.post("/add_docs", files=[("files", (name, text.encode(), "text/markdown"))],
                    data={"temporary": "true"} if temporary else None)
    assert r.status_code == 200, r.text
    return r.json()["documents"][0]


def footprint(session_factory, index, settings, doc_id: str) -> dict:
    """Everything stored for a document, by kind."""
    with session_factory() as s:
        count = lambda model: s.scalar(select(func.count()).select_from(model).where(model.document_id == doc_id))  # noqa: E731
        doc = s.get(Document, doc_id)
        return {
            "document": doc is not None, "versions": count(DocumentVersion), "chunks": count(Chunk),
            "parents": count(ParentChunk), "extractions": count(DocumentExtraction), "mentions": count(GraphMention),
            "evidence": count(GraphRelationEvidence),
            "vectors": len(index.ids_where({"document_id": doc_id})),
            "files": (settings.data_dir / (doc.tenant_id if doc else "default") / doc_id).exists(),
        }


def test_logout_purges_the_sessions_temporary_documents_and_nothing_else(client, login_as, session_factory, index, settings):
    temp = add(client, "scratch.md", GRAPH_TEXT, temporary=True)
    keep = add(client, "handbook.md", "# Handbook\n\nThe Gamma Portal uses the Delta Registry for lookups.\n")
    other_user = login_as("other@example.com", role="knowledge_manager")
    theirs = add(other_user, "theirs.md", "# Theirs\n\nThe Omega Queue depends on the Sigma Store.\n", temporary=True)
    # The same account signed in elsewhere: a different session, so its temporary upload stays.
    second = signed_in("tester@example.com")
    elsewhere = add(second, "elsewhere.md", "# Elsewhere\n\nThe Kappa Cache uses the Lambda Disk.\n", temporary=True)

    before = footprint(session_factory, index, settings, temp["document_id"])
    assert before["chunks"] and before["vectors"] and before["extractions"] and before["evidence"] and before["files"]
    assert client.get(f"/documents/{temp['document_id']}").json()["temporary"] is True

    assert client.post("/auth/logout").status_code == 204
    gone = footprint(session_factory, index, settings, temp["document_id"])
    assert gone == {"document": False, "versions": 0, "chunks": 0, "parents": 0, "extractions": 0, "mentions": 0,
                    "evidence": 0, "vectors": 0, "files": False}
    # Permanent documents, the other user's and the other session's temporary documents are untouched.
    for d in (keep, theirs, elsewhere):
        left = footprint(session_factory, index, settings, d["document_id"])
        assert left["document"] and left["chunks"] and left["vectors"] and left["extractions"], (d["filename"], left)
    # And they are still retrievable.
    body = other_user.get("/ask", params={"query": "What does the Omega Queue depend on?"}).json()
    assert any(sd["metadata"]["document_id"] == theirs["document_id"] for sd in body["source_documents"])
    second.__exit__(None, None, None)


def test_temporary_uploads_never_version_or_shadow_permanent_documents(client, session_factory):
    permanent = add(client, "policy.md", "# Policy\n\nVersion one of the travel policy.\n")
    temp = add(client, "policy.md", "# Policy\n\nA scratch edit of the travel policy.\n", temporary=True)
    assert temp["outcome"] == "created" and temp["document_id"] != permanent["document_id"]
    # A permanent upload identical to someone's temporary document is not a duplicate of it.
    other = add(client, "copy.md", "# Policy\n\nA scratch edit of the travel policy.\n")
    assert other["outcome"] == "created"
    client.post("/auth/logout")
    with session_factory() as s:
        doc = s.get(Document, permanent["document_id"])
        assert doc.latest_version_number == 1 and doc.status == "indexed"
        assert s.get(Document, other["document_id"]).status == "indexed"


def test_sessions_that_end_without_sign_out_are_swept_at_the_next_sign_in(app_overrides, session_factory, index, settings):
    make_member(session_factory, "temp@example.com", "knowledge_manager")
    user = signed_in("temp@example.com")
    temp = add(user, "notes.md", GRAPH_TEXT, temporary=True)
    with session_factory() as s:  # the session expires (no sign-out happens)
        uid = s.scalar(select(User.id).where(User.email == "temp@example.com"))
        for sess in s.scalars(select(AuthSession).where(AuthSession.user_id == uid)):
            sess.expires_at = utcnow() - timedelta(minutes=1)
        s.commit()
    assert footprint(session_factory, index, settings, temp["document_id"])["vectors"]
    make_member(session_factory, "someone@example.com")
    signed_in("someone@example.com", PASSWORD).__exit__(None, None, None)  # any sign-in runs the sweep
    assert footprint(session_factory, index, settings, temp["document_id"])["document"] is False
    assert footprint(session_factory, index, settings, temp["document_id"])["vectors"] == 0
    user.__exit__(None, None, None)


def test_deleting_any_document_removes_its_extracted_text(client, session_factory):
    doc = add(client, "plain.md", "# Plain\n\nSome extracted text that must not outlive the document.\n")
    assert client.delete(f"/documents/{doc['document_id']}").status_code == 200
    with session_factory() as s:
        assert not s.scalar(select(func.count()).select_from(DocumentExtraction)
                            .where(DocumentExtraction.document_id == doc["document_id"]))
