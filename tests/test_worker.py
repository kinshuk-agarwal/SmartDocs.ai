"""Phase 2: the database-backed ingestion worker.

The API runs in worker mode here: an upload stores the files and returns a *queued* job; a
``Worker`` (the same object ``python -m smartdocs_ai.worker`` runs) claims and processes it.
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import FlakyEmbeddings, KeywordEmbeddings, make_embedder, make_pdf, upload
from sqlalchemy import func, select

from smartdocs_ai.db.base import utcnow
from smartdocs_ai.db.models import (
    Chunk, DocumentExtraction, IngestionJob, IngestionStage, JobStatus, JobType, ParentChunk, StageName,
)
from smartdocs_ai.config import Settings
from smartdocs_ai.ingestion import IngestionService, claim_job, claim_next_job, renew_lease
from smartdocs_ai.worker import Worker

TEXT = "Quarterly procurement policy: purchases above ten thousand euros need two approvals. " * 6


@pytest.fixture
def settings(settings):
    return replace(settings, ingestion_mode="worker", ingestion_max_attempts=3, ingestion_retry_backoff_seconds=0)


@pytest.fixture
def worker(settings, session_factory, index, overrides):
    return Worker(settings=settings, session_factory=session_factory, index_factory=lambda: index,
                  embedder_factory=lambda: overrides.embedder, worker_id="test-worker")


def job_row(session_factory, job_id):
    with session_factory() as s:
        return s.get(IngestionJob, job_id)


def stages(session_factory, job_id, name):
    with session_factory() as s:
        return list(s.scalars(select(IngestionStage).where(IngestionStage.job_id == job_id, IngestionStage.stage == name)
                              .order_by(IngestionStage.started_at)))


# --------------------------------------------------------------------------- queueing


def test_upload_returns_a_queued_job_and_the_worker_completes_it(client, worker, session_factory):
    r = upload(client, ("policy.txt", TEXT.encode(), "text/plain"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["job_status"] == "queued" and body["documents"][0]["status"] == "queued"
    doc_id = body["documents"][0]["document_id"]
    assert client.get(f"/documents/{doc_id}").json()["status"] == "processing"  # stored, not yet indexed
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Chunk).where(Chunk.document_id == doc_id)) == 0
    job = client.get(f"/ingestion/jobs/{body['job_id']}").json()
    assert (job["status"], job["attempts"], [st["stage"] for st in job["stages"]]) == ("queued", 0, ["store"])

    assert worker.run_once() == body["job_id"]
    job = client.get(f"/ingestion/jobs/{body['job_id']}").json()
    assert (job["status"], job["attempts"]) == ("succeeded", 1)
    assert [st["stage"] for st in job["stages"]] == ["store", "parse", "chunk", "persist_chunks", "embed", "index", "verify"]
    assert job["items"][0]["current_stage"] is None and job["items"][0]["status"] == "succeeded"
    assert client.get(f"/documents/{doc_id}").json()["status"] == "indexed"
    answer = client.get("/ask", params={"query": "procurement approvals"}).json()
    assert doc_id in {s["metadata"]["document_id"] for s in answer["source_documents"]}
    assert worker.run_once() is None  # nothing left


def test_duplicates_and_rejections_finish_without_a_worker(client, worker):
    upload(client, ("policy.txt", TEXT.encode(), "text/plain"))
    worker.run_once()
    dup = upload(client, ("copy.txt", TEXT.encode(), "text/plain")).json()
    assert dup["job_status"] == "succeeded" and dup["documents"][0]["status"] == "duplicate"  # nothing to process


# --------------------------------------------------------------------------- claiming


def test_a_job_is_claimed_by_exactly_one_worker(client, session_factory, settings):
    job_id = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    results: list[bool] = []
    barrier = threading.Barrier(4)

    def race(n):
        with session_factory() as s:
            barrier.wait()
            results.append(claim_job(s, job_id, f"w{n}", settings.worker_lease_seconds))

    threads = [threading.Thread(target=race, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [False, False, False, True]
    job = job_row(session_factory, job_id)
    assert job.status == JobStatus.RUNNING and job.attempts == 1 and job.lease_expires_at > utcnow()
    with session_factory() as s:
        assert claim_next_job(s, "late", settings.worker_lease_seconds) is None  # leased: not claimable


def test_an_expired_lease_is_reclaimed_and_the_job_resumes(client, session_factory, worker, settings):
    job_id = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    with session_factory() as s:
        assert claim_job(s, job_id, "crashed-worker", settings.worker_lease_seconds)
        s.get(IngestionJob, job_id).lease_expires_at = utcnow() - timedelta(seconds=1)  # its worker died
        s.commit()
    assert worker.run_once() == job_id
    job = job_row(session_factory, job_id)
    assert (job.status, job.attempts, job.claimed_by) == (JobStatus.SUCCEEDED, 2, None)


def test_api_startup_and_recover_leave_live_worker_jobs_alone(client, session_factory, settings, index, embedder):
    queued = upload(client, ("a.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    leased = upload(client, ("b.txt", (TEXT + " B").encode(), "text/plain")).json()["job_id"]
    with session_factory() as s:
        claim_job(s, leased, "busy-worker", settings.worker_lease_seconds)
        assert IngestionService(s, settings, index, embedder).recover_interrupted_jobs() == []
    assert job_row(session_factory, queued).status == JobStatus.QUEUED
    assert job_row(session_factory, leased).status == JobStatus.RUNNING


# --------------------------------------------------------------------------- retries and resumption


def test_transient_failures_are_retried_automatically_and_resume_after_parsing(client, worker, overrides, session_factory):
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=1), max_retries=0)
    body = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()
    job_id, doc_id = body["job_id"], body["documents"][0]["document_id"]

    worker.run_once()  # attempt 1: embedding fails
    job = client.get(f"/ingestion/jobs/{job_id}").json()
    assert (job["status"], job["attempts"]) == ("queued", 1)
    assert job["next_attempt_at"] and "retrying automatically" in job["error"]
    assert job["items"][0]["status"] == "queued" and job["items"][0]["error_code"] == "embedding_failed"
    assert client.get(f"/documents/{doc_id}").json()["status"] == "processing"  # not shown as failed meanwhile

    worker.run_once()  # attempt 2: succeeds, without parsing again
    job = client.get(f"/ingestion/jobs/{job_id}").json()
    assert (job["status"], job["attempts"]) == ("succeeded", 2)
    parses = stages(session_factory, job_id, "parse")
    assert len(parses) == 2 and parses[1].details["reused_extraction"] is True
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DocumentExtraction)
                        .where(DocumentExtraction.document_id == doc_id)) == 1
    # Totals count each item once even though it ran twice; attempts still count every try.
    assert job["metrics"]["chunks_accepted"] == stages(session_factory, job_id, "chunk")[-1].output_count
    assert job["metrics"]["documents_processed"] == 1 and job["metrics"]["embedding_attempts"] >= 2


def test_a_resumed_job_does_not_re_embed_verified_vectors(client, worker, overrides, session_factory, index):
    # Batches of 2 texts; the second batch fails once: the first batch's vectors are written and verified.
    flaky = FlakyEmbeddings(failures=0)
    original = flaky.embed_documents
    state = {"n": 0}

    def fail_second_batch_once(texts):
        state["n"] += 1
        if state["n"] == 2:
            raise TimeoutError("timed out")
        return original(texts)

    flaky.embed_documents = fail_second_batch_once
    overrides.embedder = make_embedder(flaky, batch_size=2, max_retries=0)
    job_id = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    worker.run_once()
    first = stages(session_factory, job_id, "embed")[0]
    assert first.status == "partial" and first.output_count == 2 and first.failed_count > 0
    assert job_row(session_factory, job_id).status == JobStatus.QUEUED  # partial_index_failure is transient

    worker.run_once()
    second = stages(session_factory, job_id, "embed")[1]
    assert second.details["reused_vectors"] == 2 and second.input_count == first.failed_count  # only the rest
    assert job_row(session_factory, job_id).status == JobStatus.SUCCEEDED
    with session_factory() as s:
        ids = list(s.scalars(select(Chunk.id)))
    assert index.existing_ids(ids) == set(ids)


def test_permanent_failures_are_not_retried(client, worker, session_factory):
    job_id = upload(client, ("scan.pdf", b"%PDF-1.4 this is not really a pdf", "application/pdf")).json()["job_id"]
    worker.run_once()
    job = job_row(session_factory, job_id)
    assert (job.status, job.attempts) == (JobStatus.FAILED, 1)
    assert worker.run_once() is None


def test_retries_stop_after_max_attempts(client, worker, overrides, session_factory):
    overrides.embedder = make_embedder(FlakyEmbeddings(failures=99), max_retries=0)
    job_id = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    for _ in range(3):
        assert worker.run_once() == job_id
    job = client.get(f"/ingestion/jobs/{job_id}").json()
    assert (job["status"], job["attempts"], job["next_attempt_at"]) == ("failed", 3, None)
    assert job["items"][0]["error_code"] == "embedding_failed"
    assert worker.run_once() is None
    # A manual retry is still possible and resumes (parse output reused).
    overrides.embedder = make_embedder(KeywordEmbeddings())
    retry = client.post(f"/ingestion/jobs/{job_id}/retry").json()
    assert retry["status"] == "queued"
    worker.run_once()
    assert job_row(session_factory, retry["id"]).status == JobStatus.SUCCEEDED
    assert stages(session_factory, retry["id"], "parse")[0].details["reused_extraction"] is True


def test_a_job_that_keeps_killing_its_worker_is_stopped(client, worker, session_factory, settings):
    job_id = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    for n in range(3):  # three workers die mid-job
        with session_factory() as s:
            claim_job(s, job_id, f"dead-{n}", settings.worker_lease_seconds)
            s.get(IngestionJob, job_id).lease_expires_at = utcnow() - timedelta(seconds=1)
            s.commit()
    worker.run_once()  # fourth claim exceeds max_attempts
    job = client.get(f"/ingestion/jobs/{job_id}").json()
    assert job["status"] == "interrupted" and job["items"][0]["error_code"] == "worker_lost"


def test_a_document_deleted_while_queued_is_skipped(client, worker, session_factory):
    body = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()
    assert client.delete(f"/documents/{body['documents'][0]['document_id']}").status_code == 200
    worker.run_once()
    job = client.get(f"/ingestion/jobs/{body['job_id']}").json()
    assert job["status"] == "failed" and job["items"][0]["error_code"] == "document_gone"


def test_reindex_is_queued_and_processed_by_the_worker(client, worker):
    doc = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["documents"][0]["document_id"]
    worker.run_once()
    job = client.post(f"/documents/{doc}/reindex").json()
    assert job["status"] == "queued"
    worker.run_once()
    assert client.get(f"/ingestion/jobs/{job['id']}").json()["status"] == "succeeded"
    assert client.get(f"/documents/{doc}").json()["status"] == "indexed"


# --------------------------------------------------------------------------- structure persistence


MARKDOWN = """# Procurement Handbook

Introductory words about why this handbook exists and who should read it before buying anything.

## Approvals

Purchases above ten thousand euros need two approvals from budget owners in the finance team.

### Emergency purchases

During an incident the on-call lead may approve a purchase alone and file the paperwork later.

## Suppliers

New suppliers are onboarded through the vendor portal after a security and finance review.
"""


def test_sections_and_structure_are_persisted(client, worker, session_factory):
    doc = upload(client, ("handbook.md", MARKDOWN.encode(), "text/markdown")).json()["documents"][0]["document_id"]
    worker.run_once()
    with session_factory() as s:
        extraction = s.scalar(select(DocumentExtraction).where(DocumentExtraction.document_id == doc))
        assert extraction.parser.startswith("text:") and extraction.char_count > 0
        assert [(h["level"], h["title"]) for h in extraction.structure["headings"]] == [
            (1, "Procurement Handbook"), (2, "Approvals"), (3, "Emergency purchases"), (2, "Suppliers")]
        assert "source" not in extraction.pages[0]["metadata"]  # no absolute file paths stored
        parents = list(s.scalars(select(ParentChunk).where(ParentChunk.document_id == doc).order_by(ParentChunk.parent_index)))
        paths = [p.section_path for p in parents]
        assert ["Procurement Handbook", "Approvals", "Emergency purchases"] in paths
        assert ["Procurement Handbook", "Suppliers"] in paths  # a sibling section closes the deeper one
        emergency = next(p for p in parents if p.section_path[-1] == "Emergency purchases")
        assert emergency.section_level == 3 and emergency.text.startswith("### Emergency purchases")
        children = list(s.scalars(select(Chunk).where(Chunk.parent_chunk_id == emergency.id)))
        assert children and all(c.section_path == emergency.section_path for c in children)


def test_pdf_sections_keep_page_references(client, worker, session_factory):
    pdf = make_pdf([
        "1. Scope This standard applies to every production system and its operators.",
        "2. Access Control Administrators review privileged access every quarter.",
    ])
    doc = upload(client, ("standard.pdf", pdf, "application/pdf")).json()["documents"][0]["document_id"]
    worker.run_once()
    with session_factory() as s:
        extraction = s.scalar(select(DocumentExtraction).where(DocumentExtraction.document_id == doc))
        assert extraction.parser.startswith("pypdf:") and extraction.page_count == 2
        chunks = list(s.scalars(select(Chunk).where(Chunk.document_id == doc)))
        assert {c.page for c in chunks} == {1, 2}


def test_worker_mode_uploads_never_load_the_embedding_model_in_the_api(client):
    from smartdocs_ai import main
    from smartdocs_ai.embedding import get_embedding_service

    def must_not_load():
        raise AssertionError("the API loaded the embedding model for a queued upload")

    main.app.dependency_overrides[get_embedding_service] = must_not_load
    r = upload(client, ("policy.txt", TEXT.encode(), "text/plain"))
    assert r.status_code == 200 and r.json()["job_status"] == "queued"
    doc = r.json()["documents"][0]["document_id"]
    assert client.post(f"/documents/{doc}/reindex").status_code in (200, 409)  # queued, no model either


def test_a_job_cannot_be_claimed_while_its_files_are_still_being_stored(client, session_factory, settings, index, embedder):
    """Regression: a worker polling during a 12-file upload claimed the job after 5 files were stored,
    finished it, and the other 7 stayed queued forever. Jobs are 'receiving' until every file is stored."""
    from smartdocs_ai.ingestion import IncomingFile

    with session_factory() as s:
        service = IngestionService(s, settings, index, embedder)
        job = service._start_job(JobType.UPLOAD)
        assert job.status == JobStatus.RECEIVING
        service._ingest_incoming(job, 0, IncomingFile("a.txt", "a.txt", TEXT.encode()))
        assert claim_next_job(s, "eager-worker", settings.worker_lease_seconds) is None  # mid-upload: not claimable
        service._ingest_incoming(job, 1, IncomingFile("b.txt", "b.txt", (TEXT + " B").encode()))
        job = service._settle_enqueued(job)
        assert job.status == JobStatus.QUEUED
        assert claim_next_job(s, "eager-worker", settings.worker_lease_seconds) == job.id


# --------------------------------------------------------------------------- lease renewal


class SlowStepEmbeddings(KeywordEmbeddings):
    """One embedding call that outlasts the lease several times over; ``during`` runs inside it."""

    def __init__(self, seconds: float, during=None):
        super().__init__()
        self.seconds, self.during, self.observed = seconds, during, []

    def embed_documents(self, texts):
        if self.during:
            self.observed.append(self.during())
        time.sleep(self.seconds)
        return super().embed_documents(texts)


def test_a_step_longer_than_the_lease_keeps_the_job(client, session_factory, settings, index):
    """The lease is renewed on a timer, not only between steps: a single step lasting several leases
    neither loses the job nor lets another worker claim it."""
    settings = replace(settings, worker_lease_seconds=1)  # renewed every ~0.33 s

    def other_worker_tries_to_claim():
        time.sleep(1.5)  # well past the original lease
        with session_factory() as s:
            return claim_next_job(s, "other-worker", settings.worker_lease_seconds)

    slow = SlowStepEmbeddings(seconds=1.0, during=other_worker_tries_to_claim)
    worker = Worker(settings=settings, session_factory=session_factory, index_factory=lambda: index,
                    embedder_factory=lambda: make_embedder(slow), worker_id="slow-worker")
    job_id = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    assert worker.run_once() == job_id
    assert slow.observed == [None]  # the job was never claimable while slow-worker held it
    job = job_row(session_factory, job_id)
    assert (job.status, job.attempts, job.claimed_by) == (JobStatus.SUCCEEDED, 1, None)


def test_a_worker_that_lost_its_lease_stops_without_writing(client, session_factory, settings, index):
    """If the lease lapsed anyway (e.g. the database was unreachable for a whole lease) and another
    worker took the job, the first worker abandons it: no further stages, no promotion, no settling."""
    settings = replace(settings, worker_lease_seconds=1)

    def taken_over():
        with session_factory() as s:
            job = s.scalars(select(IngestionJob).where(IngestionJob.claimed_by == "first-worker")).one()
            job.claimed_by, job.lease_expires_at = "second-worker", utcnow() + timedelta(minutes=5)
            s.commit()
            return job.id

    slow = SlowStepEmbeddings(seconds=1.0, during=taken_over)  # the keeper notices within ~0.33 s
    worker = Worker(settings=settings, session_factory=session_factory, index_factory=lambda: index,
                    embedder_factory=lambda: make_embedder(slow), worker_id="first-worker")
    r = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()
    job_id, doc_id = r["job_id"], r["documents"][0]["document_id"]
    assert worker.run_once() == job_id
    job = job_row(session_factory, job_id)
    assert (job.status, job.claimed_by) == (JobStatus.RUNNING, "second-worker")  # untouched: not ours
    assert [s.stage for s in stages(session_factory, job_id, StageName.INDEX)] == []
    assert stages(session_factory, job_id, StageName.EMBED) == []  # the interrupted stage records nothing
    assert client.get(f"/documents/{doc_id}").json()["status"] == "processing"  # not promoted


def test_renew_lease_only_extends_a_lease_the_worker_still_holds(client, session_factory, settings):
    job_id = upload(client, ("policy.txt", TEXT.encode(), "text/plain")).json()["job_id"]
    with session_factory() as s:
        assert claim_job(s, job_id, "w1", settings.worker_lease_seconds)
        assert renew_lease(s, job_id, "w1", settings.worker_lease_seconds)
        assert not renew_lease(s, job_id, "w2", settings.worker_lease_seconds)  # cannot steal it


def test_ingestion_mode_defaults_to_worker_when_a_chroma_server_is_configured(monkeypatch):
    monkeypatch.delenv("INGESTION_MODE", raising=False)
    monkeypatch.delenv("CHROMA_HOST", raising=False)
    assert Settings.from_env().ingestion_mode == "inline"  # embedded index: no worker could run
    monkeypatch.setenv("CHROMA_HOST", "localhost")
    assert Settings.from_env().ingestion_mode == "worker"
    monkeypatch.setenv("INGESTION_MODE", "inline")
    assert Settings.from_env().ingestion_mode == "inline"  # explicit choice wins
    monkeypatch.delenv("WORKER_LEASE_SECONDS", raising=False)
    assert Settings.from_env().worker_lease_seconds == 120
