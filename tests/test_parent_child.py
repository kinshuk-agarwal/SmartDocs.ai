"""Phase 3: parent-child chunking and its integration with ingestion, versioning and the index."""
from __future__ import annotations

from dataclasses import replace

from conftest import FlakyEmbeddings, KeywordEmbeddings, make_embedder, make_pdf, upload
from langchain_core.documents import Document as LCDocument
from sqlalchemy import func, select

from smartdocs_ai import cli
from smartdocs_ai.chunking import (
    build_chunks,
    chunk_parent_child,
    chunking_strategy,
    estimate_tokens,
)
from smartdocs_ai.db.models import Chunk, IndexRecord, IndexStatus, ParentChunk

SECTIONED_MD = """# Access control

Every employee receives a unique account. Accounts are reviewed every quarter by the owning manager.
Shared accounts are not allowed for production systems under any circumstances.

## Password rules

Passwords must be at least fourteen characters long and are rotated when a compromise is suspected.
Multi-factor authentication is required for remote access and for every administrative console.

# Deployment process

Releases go out on Tuesdays after the change advisory board approves the change ticket.
Rollbacks follow the runbook and are announced in the operations channel within ten minutes.
"""

LONG_TEXT = " ".join(f"Paragraph {i} explains the vendor onboarding checklist and its review steps." for i in range(40))


def count(session, model, *where):
    return session.scalar(select(func.count()).select_from(model).where(*where))


# --------------------------------------------------------------------------- unit: chunker


def test_parent_child_ids_are_stable_and_scoped_to_version(settings):
    pages = [LCDocument(page_content=LONG_TEXT)]
    a = chunk_parent_child(pages, document_version_id="v1", settings=settings)
    b = chunk_parent_child(pages, document_version_id="v1", settings=settings)
    other = chunk_parent_child(pages, document_version_id="v2", settings=settings)
    assert len(a.parents) > 1 and len(a.accepted) > len(a.parents)
    assert [p.id for p in a.parents] == [p.id for p in b.parents]
    assert [c.id for c in a.accepted] == [c.id for c in b.accepted]
    assert not {p.id for p in a.parents} & {p.id for p in other.parents}
    assert not {c.id for c in a.accepted} & {c.id for c in other.accepted}


def test_children_belong_to_parents_with_exact_offsets(settings):
    pages = [LCDocument(page_content=LONG_TEXT)]
    result = chunk_parent_child(pages, document_version_id="v1", settings=settings)
    parents = {p.id: p for p in result.parents}
    assert [c.chunk_index for c in result.accepted] == list(range(len(result.accepted)))
    for p in result.parents:
        assert LONG_TEXT[p.start_index:p.end_index] == p.text
        kids = [c for c in result.accepted if c.parent_id == p.id]
        assert len(kids) == p.child_count > 0
        assert [c.position_in_parent for c in kids] == list(range(len(kids)))
    for c in result.accepted:
        parent = parents[c.parent_id]
        assert c.level == "child"
        assert LONG_TEXT[c.start_index:c.end_index] == c.text  # offsets are exact
        assert parent.start_index <= c.start_index and c.end_index <= parent.end_index  # never crosses its parent


def test_chunk_sizes_follow_configuration(settings):
    pages = [LCDocument(page_content=LONG_TEXT)]
    result = chunk_parent_child(pages, document_version_id="v1", settings=settings)
    assert all(c.token_count == estimate_tokens(c.text) <= settings.child_chunk_tokens for c in result.accepted)
    assert all(p.token_count <= settings.parent_chunk_tokens for p in result.parents)
    bigger = replace(settings, parent_chunk_tokens=200, child_chunk_tokens=80, child_chunk_overlap_tokens=10)
    coarse = chunk_parent_child(pages, document_version_id="v1", settings=bigger)
    assert len(coarse.accepted) < len(result.accepted)
    assert chunking_strategy(bigger) != chunking_strategy(settings)
    assert not {c.id for c in coarse.accepted} & {c.id for c in result.accepted}  # strategy is part of the ID


def test_default_sizes_are_configuration_not_limits():
    from smartdocs_ai.config import Settings

    s = Settings.from_env()
    assert (s.parent_chunk_tokens, s.child_chunk_tokens, s.child_chunk_overlap_tokens) == (2000, 400, 50)
    assert s.chunking_mode == "parent_child"


def test_invalid_chunk_configuration_is_rejected(settings):
    import pytest

    with pytest.raises(ValueError):
        replace(settings, parent_chunk_tokens=10, child_chunk_tokens=20).validated()
    with pytest.raises(ValueError):
        replace(settings, child_chunk_tokens=20, child_chunk_overlap_tokens=20).validated()


def test_children_never_cross_pages_but_parents_may(settings):
    pages = [
        LCDocument(page_content="Onboarding checklist for new hires", metadata={"page": 0}),
        LCDocument(page_content="Expense reimbursement requires receipts", metadata={"page": 1}),
    ]
    result = chunk_parent_child(pages, document_version_id="v1", settings=settings)
    assert len(result.parents) == 1
    assert (result.parents[0].page_start, result.parents[0].page_end) == (1, 2)
    assert [(c.page, c.page_end) for c in result.accepted] == [(1, 1), (2, 2)]


def test_markdown_headings_become_section_titles(settings):
    result = chunk_parent_child([LCDocument(page_content=SECTIONED_MD)], document_version_id="v1",
                                settings=settings, file_type="md")
    titles = {c.section_title for c in result.accepted}
    assert {"Access control", "Password rules", "Deployment process"} <= titles
    pw = next(c for c in result.accepted if "fourteen characters" in c.text)
    assert pw.section_title == "Password rules"


def test_flat_mode_is_still_available(settings):
    flat = replace(settings, chunking_mode="flat")
    result = build_chunks([LCDocument(page_content=LONG_TEXT)], document_version_id="v1", settings=flat)
    assert result.parents == [] and result.accepted and all(c.level is None for c in result.accepted)
    assert chunking_strategy(flat) == "recursive_character:size=200:overlap=20"


# --------------------------------------------------------------------------- ingestion


def _upload_md(client, name="security.md", text=SECTIONED_MD):
    body = upload(client, (name, text.encode(), "text/markdown")).json()
    return body["documents"][0]["document_id"], body["documents"][0]["document_version_id"]


def test_upload_stores_parents_and_children_and_indexes_only_children(client, session, index):
    doc_id, version_id = _upload_md(client)
    parents = count(session, ParentChunk, ParentChunk.document_version_id == version_id)
    children = list(session.scalars(select(Chunk).where(Chunk.document_version_id == version_id)))
    assert parents > 1 and len(children) > parents
    assert {c.chunk_level for c in children} == {"child"}
    parent_ids = set(session.scalars(select(ParentChunk.id).where(ParentChunk.document_version_id == version_id)))
    assert {c.parent_chunk_id for c in children} == parent_ids
    # Only children are embedded: every vector is a child chunk, and no parent ID is in Chroma.
    assert index.existing_ids([c.id for c in children]) == {c.id for c in children}
    assert not index.existing_ids(list(parent_ids))
    meta = index.metadata_for([children[0].id])[children[0].id]
    assert meta["chunk_level"] == "child" and meta["parent_chunk_id"] == children[0].parent_chunk_id
    assert meta["document_version_id"] == version_id and meta["classification_revision"] == 0


def test_parents_endpoint_and_children_by_parent(client):
    doc_id, version_id = _upload_md(client)
    parents = client.get(f"/documents/{doc_id}/parents").json()
    assert parents["document_version_id"] == version_id and parents["chunking_strategy"].startswith("parent_child")
    assert [p["parent_index"] for p in parents["parents"]] == list(range(parents["total"]))
    detail = client.get(f"/documents/{doc_id}").json()
    assert sum(p["child_count"] for p in parents["parents"]) == detail["chunk_count"]
    assert detail["current_version"]["parent_chunk_count"] == parents["total"]
    first = parents["parents"][0]
    kids = client.get(f"/documents/{doc_id}/chunks", params={"parent_id": first["id"], "limit": 200}).json()
    assert kids["total"] == first["child_count"]
    assert all(c["parent_chunk_id"] == first["id"] for c in kids["chunks"])
    assert all(first["text"].find(c["text"]) >= 0 for c in kids["chunks"])


def test_ask_sources_carry_parent_and_section(client):
    _upload_md(client)
    body = client.get("/ask", params={"query": "password length fourteen characters", "k": 1}).json()
    meta = body["source_documents"][0]["metadata"]
    assert meta["chunk_level"] == "child" and meta["parent_chunk_id"]
    assert meta["section_title"] == "Password rules"


def test_pdf_children_keep_exact_pages(client, session):
    pdf = make_pdf(["Onboarding checklist for new hires", "Expense reimbursement requires receipts"])
    body = upload(client, ("handbook.pdf", pdf, "application/pdf")).json()
    vid = body["documents"][0]["document_version_id"]
    parent = session.scalars(select(ParentChunk).where(ParentChunk.document_version_id == vid)).one()
    assert (parent.page_start, parent.page_end) == (1, 2)
    pages = sorted(session.scalars(select(Chunk.page).where(Chunk.document_version_id == vid)))
    assert pages == [1, 2]


def test_reindex_reuses_parent_and_child_ids_without_duplicates(client, session, index):
    doc_id, version_id = _upload_md(client)
    parents_before = set(session.scalars(select(ParentChunk.id).where(ParentChunk.document_version_id == version_id)))
    children_before = set(session.scalars(select(Chunk.id).where(Chunk.document_version_id == version_id)))
    vectors_before = index.count()
    assert client.post(f"/documents/{doc_id}/reindex").json()["status"] == "succeeded"
    session.expire_all()
    assert set(session.scalars(select(ParentChunk.id).where(ParentChunk.document_version_id == version_id))) == parents_before
    assert set(session.scalars(select(Chunk.id).where(Chunk.document_version_id == version_id))) == children_before
    assert index.count() == vectors_before
    assert client.get("/index/stats", params={"verify": True}).json()["consistent"] is True


def test_new_version_keeps_old_version_traceable(client, session, index):
    doc_id, v1 = _upload_md(client)
    v1_children = set(session.scalars(select(Chunk.id).where(Chunk.document_version_id == v1)))
    edited = SECTIONED_MD.replace("fourteen", "sixteen")
    doc_id2, v2 = _upload_md(client, text=edited)
    assert doc_id2 == doc_id and v2 != v1
    # Old version: rows kept for traceability, vectors retired.
    old = client.get(f"/documents/{doc_id}/parents", params={"version_id": v1}).json()
    assert old["version_number"] == 1 and old["total"] > 0
    assert count(session, Chunk, Chunk.document_version_id == v1) == len(v1_children)
    assert not index.existing_ids(list(v1_children))
    assert count(session, IndexRecord, IndexRecord.document_version_id == v1,
                 IndexRecord.status == IndexStatus.REMOVED) == len(v1_children)
    assert client.get("/index/stats", params={"verify": True}).json()["consistent"] is True


def test_failed_ingestion_is_recoverable_without_duplicate_chunks(client, session, overrides):
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=99), max_retries=0)
    r = upload(client, ("security.md", SECTIONED_MD.encode(), "text/markdown"))
    assert r.status_code == 502
    job_id, vid = r.json()["job_id"], r.json()["documents"][0]["document_version_id"]
    parents_after_failure = count(session, ParentChunk, ParentChunk.document_version_id == vid)
    assert parents_after_failure > 0  # chunking succeeded, embedding failed
    overrides.embedder = make_embedder(KeywordEmbeddings())
    retried = client.post(f"/ingestion/jobs/{job_id}/retry").json()
    assert retried["status"] == "succeeded"
    session.expire_all()
    assert count(session, ParentChunk, ParentChunk.document_version_id == vid) == parents_after_failure
    assert client.get("/index/stats", params={"verify": True}).json()["consistent"] is True


def test_delete_removes_parents_children_and_vectors(client, session, index):
    doc_id, vid = _upload_md(client)
    assert client.delete(f"/documents/{doc_id}").status_code == 200
    assert count(session, ParentChunk, ParentChunk.document_id == doc_id) == 0
    assert count(session, Chunk, Chunk.document_id == doc_id) == 0
    assert index.ids_where({"document_id": doc_id}) == set()


def test_flat_documents_are_rechunked_to_parent_child(settings, session_factory, index, embedder, monkeypatch):
    """Phase 0.1 / flat chunks migrate on reindex: stale flat vectors are removed, nothing is duplicated."""
    from smartdocs_ai.ingestion import IncomingFile, IngestionService

    flat = replace(settings, chunking_mode="flat")
    with session_factory() as s:
        job = IngestionService(s, flat, index, embedder).upload(
            [IncomingFile("notes.txt", "notes.txt", LONG_TEXT.encode())]
        )
        doc_id = job.items[0].document_id
        flat_ids = set(s.scalars(select(Chunk.id).where(Chunk.document_id == doc_id)))
        assert s.scalar(select(func.count()).select_from(ParentChunk)) == 0

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr("smartdocs_ai.vector_store.get_vector_index", lambda: index)
    monkeypatch.setattr("smartdocs_ai.embedding.get_embedding_service", lambda: embedder)
    assert cli.main(["rechunk", "--dry-run"]) == 0
    assert cli.main(["rechunk"]) == 0
    assert cli.main(["rechunk"]) == 0  # idempotent: nothing left to re-chunk

    with session_factory() as s:
        children = set(s.scalars(select(Chunk.id).where(Chunk.document_id == doc_id)))
        assert children and not children & flat_ids
        assert not index.existing_ids(list(flat_ids))
        assert index.existing_ids(list(children)) == children
        assert s.scalar(select(func.count()).select_from(ParentChunk).where(ParentChunk.document_id == doc_id)) > 0
