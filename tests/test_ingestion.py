"""Phase 1: persistent, recoverable, traceable ingestion."""
from __future__ import annotations

import pytest
from conftest import (
    TEST_MODEL,
    FlakyEmbeddings,
    KeywordEmbeddings,
    PoisonEmbeddings,
    make_embedder,
    make_pdf,
    upload,
)
from sqlalchemy import func, select

from smartdocs_ai.db.models import (
    AuditEvent,
    Chunk,
    Document,
    DocumentVersion,
    IndexRecord,
    IndexStatus,
    IngestionJob,
    IngestionJobItem,
    JobStatus,
)
from smartdocs_ai.errors import IndexConfigurationError
from smartdocs_ai.ingestion import IncomingFile, IngestionService
from smartdocs_ai.rag_pipeline import NO_CONTEXT_ANSWER
from smartdocs_ai.vector_store import VectorIndex

POLICY = "Vacation policy: employees accrue twenty vacation days per year. " * 6
POLICY_V2 = "Vacation policy update: employees now accrue thirty vacation days per year. " * 6
SECURITY = "Security guidelines: passwords must be rotated every ninety days for VPN access. " * 6


def count(session, model, *where):
    return session.scalar(select(func.count()).select_from(model).where(*where))


def doc_id_of(resp) -> str:
    return resp.json()["documents"][0]["document_id"]


def chroma_ids_for(index, document_id):
    return index.ids_where({"document_id": document_id})


def assert_consistent(client):
    stats = client.get("/index/stats", params={"verify": True}).json()
    assert stats["consistent"], stats
    assert stats["missing_in_chroma_count"] == 0 and stats["orphaned_in_chroma_count"] == 0
    assert stats["sql_indexed_vectors"] == stats["chroma_vectors"]
    return stats


# --------------------------------------------------------------------------- duplicates & versions


def test_duplicate_upload_is_detected_by_content_hash(client, session, index):
    first = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    vectors_before = index.count()
    second = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    renamed = upload(client, ("copy of policy.txt", POLICY.encode(), "text/plain"))

    for r in (second, renamed):
        assert r.status_code == 200, r.text
        item = r.json()["documents"][0]
        assert item["outcome"] == "duplicate" and item["status"] == "duplicate"
        assert item["document_id"] == doc_id_of(first)
    assert renamed.json()["uploaded"] == ["copy of policy.txt"]

    assert count(session, Document) == 1
    assert count(session, DocumentVersion) == 1
    assert index.count() == vectors_before
    job = client.get(f"/ingestion/jobs/{second.json()['job_id']}").json()
    assert job["metrics"]["documents_duplicate"] == 1
    assert job["metrics"]["chunks_persisted"] == 0
    assert job["metrics"]["embedding_attempts"] == 0
    assert count(session, AuditEvent, AuditEvent.action == "document.duplicate_detected") == 2


def test_new_version_supersedes_old_and_retires_its_vectors(client, session, index):
    v1 = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    doc_id = doc_id_of(v1)
    v1_ids = chroma_ids_for(index, doc_id)
    v2 = upload(client, ("policy.txt", POLICY_V2.encode(), "text/plain"))
    assert v2.json()["documents"][0]["outcome"] == "new_version"

    detail = client.get(f"/documents/{doc_id}").json()
    assert detail["latest_version_number"] == 2
    assert [v["status"] for v in detail["versions"]] == ["superseded", "indexed"]
    assert detail["current_version"]["version_number"] == 2

    v2_ids = chroma_ids_for(index, doc_id)
    assert v2_ids and not (v1_ids & v2_ids)
    assert detail["indexed_chunk_count"] == len(v2_ids)
    removed = count(session, IndexRecord, IndexRecord.status == IndexStatus.REMOVED)
    assert removed == len(v1_ids)
    # Superseded chunk text stays in SQL as history.
    assert count(session, Chunk, Chunk.document_id == doc_id) == len(v1_ids) + len(v2_ids)

    body = client.get("/ask", params={"query": "how many vacation days", "k": 5}).json()
    assert body["source_documents"]
    assert all(d["metadata"]["version_number"] == 2 for d in body["source_documents"])
    assert all("thirty" in d["content"] for d in body["source_documents"])
    assert_consistent(client)


# --------------------------------------------------------------------------- stable IDs & reindex


def test_reindex_keeps_chunk_ids_stable(client, session, index):
    r = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    doc_id = doc_id_of(r)
    sql_before = set(session.scalars(select(Chunk.id).where(Chunk.document_id == doc_id)))
    chroma_before = chroma_ids_for(index, doc_id)
    assert sql_before == chroma_before and len(sql_before) > 1

    job = client.post(f"/documents/{doc_id}/reindex")
    assert job.status_code == 200, job.text
    job = job.json()
    assert job["job_type"] == "reindex" and job["status"] == "succeeded"
    assert job["items"][0]["outcome"] == "reindex"
    assert job["metrics"]["vectors_verified"] == len(sql_before)

    session.expire_all()
    assert set(session.scalars(select(Chunk.id).where(Chunk.document_id == doc_id))) == sql_before
    assert chroma_ids_for(index, doc_id) == chroma_before
    assert client.get(f"/documents/{doc_id}").json()["status"] == "indexed"
    assert_consistent(client)


def test_reindex_unknown_or_deleted_document_is_404(client):
    r = client.post("/documents/doesnotexist/reindex")
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    doc_id = doc_id_of(upload(client, ("a.txt", b"alpha text", "text/plain")))
    client.delete(f"/documents/{doc_id}")
    assert client.post(f"/documents/{doc_id}/reindex").status_code == 404


# --------------------------------------------------------------------------- failures


def test_permanent_embedding_failure_is_tracked_not_reported_as_indexed(client, session, overrides):
    overrides.embedder = make_embedder(PoisonEmbeddings(), batch_size=1, max_retries=1)
    text = ("Clean paragraph about onboarding. " * 8 + "\n\n") + ("POISON paragraph. " * 8)
    r = upload(client, ("mixed.txt", text.encode(), "text/plain"))
    assert r.status_code == 502, r.text  # server-side failure, not the client's fault
    body = r.json()
    assert body["code"] == "partial_index_failure"

    job = client.get(f"/ingestion/jobs/{body['job_id']}").json()
    m = job["metrics"]
    assert job["status"] == "failed"
    assert m["documents_failed"] == 1 and m["documents_processed"] == 0
    assert m["embedding_failures"] >= 1
    assert m["embedding_successes"] + m["embedding_failures"] == m["chunks_accepted"]
    # Each failing chunk was tried 1 + max_retries times.
    assert m["embedding_attempts"] == m["embedding_successes"] + 2 * m["embedding_failures"]
    assert m["vectors_verified"] == m["embedding_successes"]  # only what is really in Chroma
    embed_stage = next(s for s in job["stages"] if s["stage"] == "embed")
    assert embed_stage["status"] == "partial"

    failed = count(session, IndexRecord, IndexRecord.status == IndexStatus.FAILED)
    assert failed == m["embedding_failures"]
    doc = client.get(f"/documents/{job['items'][0]['document_id']}").json()
    assert doc["status"] == "failed"
    # A partially indexed version is never served.
    assert client.get("/ask", params={"query": "onboarding paragraph"}).json()["answer"] == NO_CONTEXT_ANSWER
    assert_consistent(client)


def test_total_embedding_failure_returns_502(client, overrides):
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=99), max_retries=2)
    r = upload(client, ("a.txt", b"some text worth embedding", "text/plain"))
    assert r.status_code == 502
    assert r.json()["code"] == "embedding_failed"
    job = client.get(f"/ingestion/jobs/{r.json()['job_id']}").json()
    assert job["metrics"]["embedding_attempts"] == 3
    assert job["metrics"]["embedding_successes"] == 0
    assert job["metrics"]["vectors_written"] == 0
    assert [s["stage"] for s in job["stages"]][-1] == "embed"


def test_transient_embedding_failure_is_retried(client, overrides):
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=1), max_retries=2)
    r = upload(client, ("a.txt", b"some text worth embedding", "text/plain"))
    assert r.status_code == 200, r.text
    m = client.get(f"/ingestion/jobs/{r.json()['job_id']}").json()["metrics"]
    assert m["embedding_attempts"] == 2 and m["embedding_successes"] == 1 and m["embedding_failures"] == 0


def test_failed_job_can_be_retried_after_the_cause_is_fixed(client, session, overrides):
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=99), max_retries=0)
    r = upload(
        client,
        ("policy.txt", POLICY.encode(), "text/plain"),
        ("security.txt", SECURITY.encode(), "text/plain"),
    )
    assert r.status_code == 502
    failed_job_id = r.json()["job_id"]

    overrides.embedder = make_embedder(KeywordEmbeddings())  # provider recovered
    retry = client.post(f"/ingestion/jobs/{failed_job_id}/retry")
    assert retry.status_code == 200, retry.text
    retry = retry.json()
    assert retry["job_type"] == "retry" and retry["status"] == "succeeded"
    assert retry["parent_job_id"] == failed_job_id and retry["retry_count"] == 1
    assert retry["metrics"]["documents_processed"] == 2

    docs = client.get("/documents").json()["documents"]
    assert {d["status"] for d in docs} == {"indexed"}
    assert client.get("/ask", params={"query": "vacation days"}).json()["sources"]
    # Retrying again is refused: nothing left to retry.
    again = client.post(f"/ingestion/jobs/{failed_job_id}/retry")
    assert again.status_code == 409 and again.json()["code"] == "conflict"
    assert_consistent(client)


def test_vector_persistence_verification_catches_silent_write_loss(client, session, index, monkeypatch):
    real_upsert = index.upsert

    def lossy_upsert(ids, embeddings, documents, metadatas):
        # Simulate a store that acknowledges the write but drops the last vector.
        real_upsert(ids[:-1], embeddings[:-1], documents[:-1], metadatas[:-1])

    monkeypatch.setattr(index, "upsert", lossy_upsert)
    r = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    assert r.status_code == 502
    job = client.get(f"/ingestion/jobs/{r.json()['job_id']}").json()
    m = job["metrics"]
    assert m["vectors_written"] == m["chunks_accepted"]  # what the store acknowledged
    assert m["vectors_verified"] == m["vectors_written"] - 1  # what is really there
    verify = next(s for s in job["stages"] if s["stage"] == "verify")
    assert verify["failed_count"] == 1
    lost = session.scalars(select(IndexRecord).where(IndexRecord.status == IndexStatus.FAILED)).all()
    assert len(lost) == 1 and "not found in index" in lost[0].error

    monkeypatch.setattr(index, "upsert", real_upsert)
    assert client.post(f"/ingestion/jobs/{job['id']}/retry").json()["status"] == "succeeded"
    assert_consistent(client)


def test_failed_new_version_keeps_previous_version_serving(client, overrides):
    v1 = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    doc_id = doc_id_of(v1)
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=99), max_retries=0)
    v2 = upload(client, ("policy.txt", POLICY_V2.encode(), "text/plain"))
    assert v2.status_code == 502

    detail = client.get(f"/documents/{doc_id}").json()
    assert detail["status"] == "indexed"
    assert detail["current_version"]["version_number"] == 1
    assert [v["status"] for v in detail["versions"]] == ["indexed", "failed"]
    overrides.embedder = make_embedder(KeywordEmbeddings())
    body = client.get("/ask", params={"query": "vacation days"}).json()
    assert body["source_documents"]
    assert all(d["metadata"]["version_number"] == 1 and "thirty" not in d["content"] for d in body["source_documents"])


# --------------------------------------------------------------------------- crash recovery


def test_interrupted_job_is_recovered_on_startup_and_retryable(client, settings, session_factory, index, embedder):
    # Simulate a crash mid-ingestion: run a real upload, then rewind its state to "running".
    with session_factory() as s:
        svc = IngestionService(s, settings, index, embedder)
        job = svc.upload([IncomingFile("policy.txt", "policy.txt", POLICY.encode())])
        job_id = job.id
        job.status = JobStatus.RUNNING
        item = job.items[0]
        item.status = "running"
        version = s.get(DocumentVersion, item.document_version_id)
        version.status = "processing"
        version.document.status = "processing"
        s.commit()

    from smartdocs_ai import main

    main.startup(main.app)  # what happens when the server restarts

    j = client.get(f"/ingestion/jobs/{job_id}").json()
    assert j["status"] == "interrupted"
    assert j["items"][0]["status"] == "failed" and "Interrupted" in j["items"][0]["error"]
    assert client.get(f"/documents/{j['items'][0]['document_id']}").json()["status"] == "failed"

    retry = client.post(f"/ingestion/jobs/{job_id}/retry").json()
    assert retry["status"] == "succeeded"
    assert client.get(f"/documents/{j['items'][0]['document_id']}").json()["status"] == "indexed"
    assert_consistent(client)


# --------------------------------------------------------------------------- deletion


def test_delete_document_removes_vectors_chunks_and_files(client, session, settings, index):
    keep = doc_id_of(upload(client, ("security.txt", SECURITY.encode(), "text/plain")))
    r = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    doc_id = doc_id_of(r)
    upload(client, ("policy.txt", POLICY_V2.encode(), "text/plain"))  # two versions on disk
    n_vectors = len(chroma_ids_for(index, doc_id))

    d = client.delete(f"/documents/{doc_id}")
    assert d.status_code == 200, d.text
    body = d.json()
    assert body["deleted"] and body["files_removed"] == 2
    assert body["vectors_removed"] == n_vectors  # only v2 vectors were live; v1 was retired at promotion

    assert chroma_ids_for(index, doc_id) == set()
    assert count(session, Chunk, Chunk.document_id == doc_id) == 0
    assert count(session, IndexRecord, IndexRecord.document_id == doc_id) == 0
    assert not (settings.data_dir / "default" / doc_id).exists()
    assert chroma_ids_for(index, keep)  # other documents untouched

    assert [x["id"] for x in client.get("/documents").json()["documents"]] == [keep]
    tomb = client.get(f"/documents/{doc_id}").json()
    assert tomb["status"] == "deleted" and tomb["deleted_at"]
    assert {v["status"] for v in tomb["versions"]} == {"deleted"}
    assert client.get("/documents", params={"include_deleted": True}).json()["total"] == 2
    assert all(s != "policy.txt" for s in client.get("/ask", params={"query": "vacation", "k": 5}).json()["sources"])
    assert client.delete(f"/documents/{doc_id}").status_code == 404
    assert count(session, AuditEvent, AuditEvent.action == "document.deleted") == 1

    # The filename is free again; re-upload creates a fresh document.
    again = upload(client, ("policy.txt", POLICY.encode(), "text/plain")).json()
    assert again["documents"][0]["outcome"] == "created"
    assert again["documents"][0]["document_id"] != doc_id
    assert_consistent(client)


# --------------------------------------------------------------------------- observability & consistency


def test_job_metrics_match_persisted_records(client, session):
    pdf = make_pdf(["Onboarding checklist for new hires", "Expense reimbursement requires receipts"])
    r = upload(
        client,
        ("handbook.pdf", pdf, "application/pdf"),
        ("policy.txt", POLICY.encode(), "text/plain"),
        ("people.csv", b"name,team\nAda,Platform\nGrace,Compilers\n", "text/csv"),
    )
    assert r.status_code == 200, r.text
    job = client.get(f"/ingestion/jobs/{r.json()['job_id']}").json()
    m = job["metrics"]

    versions = session.scalars(select(DocumentVersion)).all()
    assert m["documents_received"] == m["documents_processed"] == 3
    assert m["pages_processed"] == 2  # only PDFs have pages
    assert m["text_chars_extracted"] == sum(v.char_count for v in versions)
    assert m["chunks_persisted"] == count(session, Chunk) == m["chunks_accepted"]
    assert m["chunks_generated"] == m["chunks_accepted"] + m["chunks_rejected"]
    assert m["vectors_verified"] == count(session, IndexRecord, IndexRecord.verified_at.is_not(None))
    assert m["embedding_successes"] == m["embedding_attempts"] == m["chunks_accepted"]
    assert m["embedding_model"] == TEST_MODEL and m["embedding_dimensions"] == 256
    assert m["index_version"] == "v2"
    assert m["duration_ms"] is not None and m["duration_ms"] >= 0

    stages = [s["stage"] for s in job["stages"] if s["job_item_id"] == job["items"][0]["id"]]
    assert stages == ["store", "parse", "chunk", "persist_chunks", "embed", "index", "verify"]
    assert all(s["duration_ms"] is not None for s in job["stages"])

    totals = client.get("/ingestion/metrics").json()
    assert totals["jobs_total"] == 1 and totals["jobs_by_status"] == {"succeeded": 1}
    assert totals["totals"]["chunks_persisted"] == m["chunks_persisted"]
    assert totals["embedding_models"] == [{"model": TEST_MODEL, "dimensions": 256, "jobs": 1}]


def test_sql_and_chroma_counts_stay_consistent_and_drift_is_detected(client, index, embedder, overrides):
    upload(client, ("policy.txt", POLICY.encode(), "text/plain"), ("security.txt", SECURITY.encode(), "text/plain"))
    upload(client, ("policy.txt", POLICY_V2.encode(), "text/plain"))
    doc = doc_id_of(upload(client, ("tmp.txt", b"temporary document text", "text/plain")))
    client.delete(f"/documents/{doc}")
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=99), max_retries=0)
    upload(client, ("broken.txt", b"this one fails to embed", "text/plain"))
    overrides.embedder = embedder

    stats = assert_consistent(client)
    assert stats["served_vectors"] == stats["sql_indexed_vectors"] == client.get("/store_info").json()["vectors"]
    assert stats["documents_by_status"] == {"indexed": 2, "deleted": 1, "failed": 1}

    # Inject drift: a vector Chroma has but SQL does not know about.
    index.upsert(["orphan"], [embedder.embed_query("x")], ["x"], [{"tenant_id": "default"}])
    drift = client.get("/index/stats", params={"verify": True}).json()
    assert not drift["consistent"]
    assert drift["orphaned_in_chroma"] == ["orphan"]
    # Retrieval ignores vectors with no live SQL record.
    assert all(d["metadata"].get("chunk_id") != "orphan"
               for d in client.get("/ask", params={"query": "x", "k": 8}).json()["source_documents"])


def test_documents_endpoints_shape(client):
    r = upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    listing = client.get("/documents").json()
    assert listing["total"] == 1
    d = listing["documents"][0]
    assert d["filename"] == "policy.txt" and d["status"] == "indexed" and d["tenant_id"] == "default"
    assert d["chunk_count"] == d["indexed_chunk_count"] > 0
    detail = client.get(f"/documents/{d['id']}").json()
    v = detail["current_version"]
    assert v["content_hash"] and v["size_bytes"] == len(POLICY.encode())
    assert v["chunking_strategy"] == "parent_child:parent=60:parent_overlap=0:child=24:child_overlap=4:tokens=approx_v1:clean=v1:ctx=v1:sections=v1"
    assert v["parent_chunk_count"] > 0
    assert client.get("/documents/nope").status_code == 404
    jobs = client.get("/ingestion/jobs").json()["jobs"]
    assert [j["id"] for j in jobs] == [r.json()["job_id"]]
    assert client.get("/ingestion/jobs/nope").json()["code"] == "not_found"


def test_collection_bound_to_embedding_model(settings, index):
    with pytest.raises(IndexConfigurationError):
        VectorIndex(str(settings.chroma_persist_dir), settings.chroma_collection, "v2", "some-other-model")
    # A new index version gets its own collection; the old one is untouched.
    other = VectorIndex(str(settings.chroma_persist_dir), "test_chunks_v3", "v3", "some-other-model")
    assert other.count() == 0 and index.count() == 0


def test_job_items_reference_versions(session, client):
    upload(client, ("a.txt", b"alpha text", "text/plain"))
    item = session.scalars(select(IngestionJobItem)).one()
    assert session.get(DocumentVersion, item.document_version_id).document_id == item.document_id
    assert session.scalars(select(IngestionJob)).one().status == JobStatus.SUCCEEDED
