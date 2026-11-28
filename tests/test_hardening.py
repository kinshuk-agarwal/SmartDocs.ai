"""Pre-Phase 2 API hardening: safe errors, consistent error shape, pagination, UTC timestamps,
tenant-scoped aggregates."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select, text

from conftest import KeywordEmbeddings, TEST_MODEL, make_embedder, upload
from smartdocs_ai import ingestion, queries
from smartdocs_ai.db import ensure_tenant
from smartdocs_ai.db.base import as_utc
from smartdocs_ai.db.models import (
    Chunk,
    Document,
    DocumentStatus,
    DocumentVersion,
    IndexRecord,
    IndexStatus,
    IngestionJob,
    JobStatus,
    VersionStatus,
)

# Planted in injected exceptions: must reach the server log, never an API response.
SECRET_PATH = r"C:\Users\secret-user\smartdocs\storage\data\default\abc\v1\doc.txt"
SECRET_KEY = "sk-SECRET-provider-key-123"
SECRET = f"{SECRET_PATH} api_key={SECRET_KEY}"
LEAK_MARKERS = ("secret-user", SECRET_KEY, "Traceback", "Errno", "\\Users\\", "RuntimeError", "PermissionError")

DOC_TEXT = b"Quarterly procurement policy: purchases above ten thousand need approval."


def assert_no_leak(*payloads):
    for payload in payloads:
        blob = payload if isinstance(payload, str) else json.dumps(payload)
        for marker in LEAK_MARKERS:
            assert marker not in blob, f"leaked {marker!r} in {blob[:300]}"


def assert_error_shape(body):
    assert isinstance(body.get("detail"), str) and body["detail"]
    assert isinstance(body.get("code"), str) and body["code"]


def failed_item_views(client, body):
    """Everything the API exposes about a failed upload: response, job detail, document detail."""
    job = client.get(f"/ingestion/jobs/{body['job_id']}").json()
    doc_id = body["documents"][0]["document_id"]
    doc = client.get(f"/documents/{doc_id}").json()
    return job, doc


# =========================================================================== 1. sanitised ingestion errors


def test_storage_permission_error_does_not_expose_paths(client, monkeypatch, caplog):
    def boom(target_dir, name, content):
        raise PermissionError(13, "Permission denied", SECRET)

    monkeypatch.setattr(ingestion, "store_file", boom)
    with caplog.at_level(logging.ERROR):
        r = upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    body = r.json()
    assert r.status_code == 502
    assert_error_shape(body)
    assert (body["code"], body["detail"]) == ("storage_error", "Document storage operation failed")
    job, doc = failed_item_views(client, body)
    assert job["items"][0]["error"] == "Document storage operation failed"
    assert job["items"][0]["error_code"] == "storage_error"
    assert [s["error"] for s in job["stages"]] == ["Document storage operation failed"]
    assert doc["versions"][0]["error"] == "Document storage operation failed"
    assert_no_leak(body, job, doc)
    assert "secret-user" in caplog.text  # full detail is kept server-side


def test_embedding_provider_error_is_not_leaked(client, overrides, session, caplog):
    class LeakyProvider(KeywordEmbeddings):
        def embed_documents(self, texts):
            raise RuntimeError(f"401 from provider: {SECRET}")

    overrides.embedder = make_embedder(LeakyProvider())
    with caplog.at_level(logging.WARNING):
        r = upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    body = r.json()
    assert r.status_code == 502 and body["code"] == "embedding_failed"
    assert "embedding provider returned an error" in body["detail"]
    job, doc = failed_item_views(client, body)
    assert_no_leak(body, job, doc)
    # Per-chunk index records (not exposed by the API today) are sanitised too.
    errors = set(session.scalars(select(IndexRecord.error)))
    assert errors == {"embedding failed: provider error"}
    assert SECRET_KEY in caplog.text


def test_unexpected_stage_exception_is_sanitised(client, monkeypatch, caplog):
    def boom(*a, **kw):
        raise ValueError(f"splitter exploded reading {SECRET}")

    monkeypatch.setattr(ingestion, "build_chunks", boom)
    with caplog.at_level(logging.ERROR):
        r = upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    body = r.json()
    assert r.status_code == 502
    assert (body["code"], body["detail"]) == ("internal_error", "Internal error during chunking")
    job, doc = failed_item_views(client, body)
    chunk_stage = next(s for s in job["stages"] if s["stage"] == "chunk")
    assert chunk_stage["status"] == "failed" and chunk_stage["error"] == "Internal error during chunking"
    assert_no_leak(body, job, doc)
    assert "secret-user" in caplog.text


def test_vector_write_error_is_not_leaked(client, index, monkeypatch, session):
    def boom(*a, **kw):
        raise RuntimeError(f"chroma segment error at {SECRET}")

    monkeypatch.setattr(index, "upsert", boom)
    r = upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    body = r.json()
    assert r.status_code == 502 and body["code"] == "index_write_failed"
    job, doc = failed_item_views(client, body)
    assert_no_leak(body, job, doc)
    assert set(session.scalars(select(IndexRecord.error))) == {"vector write failed"}


def test_failure_outside_a_stage_is_sanitised(client, monkeypatch):
    def boom(self, doc, version):
        raise RuntimeError(f"promotion failed: {SECRET}")

    monkeypatch.setattr(ingestion.IngestionService, "_promote", boom)
    r = upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    body = r.json()
    assert r.status_code == 502
    assert (body["code"], body["detail"]) == ("internal_error", "Internal error while processing the document")
    assert_no_leak(body, *failed_item_views(client, body))


def test_client_errors_keep_their_actionable_messages(client):
    """Sanitisation only replaces *unexpected* errors; our own messages and codes are unchanged."""
    r = upload(client, ("bad.pdf", b"%PDF-1.4 not really a pdf", "application/pdf"))
    assert r.status_code == 400 and r.json()["code"] == "parse_failed"
    assert "corrupt" in r.json()["detail"]


# --------------------------------------------------------------------------- deletion


def _uploaded_doc_id(client):
    r = upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    assert r.status_code == 200
    return r.json()["documents"][0]["document_id"]


def test_vector_delete_failure_does_not_leak_and_is_retryable(client, index, monkeypatch, caplog):
    doc_id = _uploaded_doc_id(client)
    original = index.delete_ids

    def boom(ids):
        raise RuntimeError(f"chroma delete failed: {SECRET}")

    monkeypatch.setattr(index, "delete_ids", boom)
    with caplog.at_level(logging.ERROR):
        r = client.delete(f"/documents/{doc_id}")
    body = r.json()
    assert r.status_code == 502 and body["code"] == "vector_index_error"
    assert body["document_id"] == doc_id and "retry the delete" in body["detail"]
    assert_no_leak(body)
    assert "secret-user" in caplog.text
    assert client.get(f"/documents/{doc_id}").json()["status"] == "deleting"

    monkeypatch.setattr(index, "delete_ids", original)
    assert client.delete(f"/documents/{doc_id}").status_code == 200
    assert client.get(f"/documents/{doc_id}").json()["status"] == "deleted"


def test_file_removal_failure_does_not_leak_and_is_retryable(client, monkeypatch, caplog):
    doc_id = _uploaded_doc_id(client)
    real_rmtree = ingestion.shutil.rmtree

    def boom(path, *a, **kw):
        raise PermissionError(13, "Permission denied", SECRET)

    monkeypatch.setattr(ingestion.shutil, "rmtree", boom)
    with caplog.at_level(logging.ERROR):
        r = client.delete(f"/documents/{doc_id}")
    body = r.json()
    assert r.status_code == 500 and body["code"] == "storage_error"
    assert "retry the delete" in body["detail"]
    assert_no_leak(body)
    assert "secret-user" in caplog.text
    assert client.get(f"/documents/{doc_id}").json()["status"] == "deleting"

    monkeypatch.setattr(ingestion.shutil, "rmtree", real_rmtree)
    retry = client.delete(f"/documents/{doc_id}")
    assert retry.status_code == 200 and retry.json()["files_removed"] == 1


# --------------------------------------------------------------------------- /ask


def test_ask_provider_errors_are_not_leaked(client, overrides):
    from conftest import RecordingLLM

    upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    overrides.llm = RecordingLLM(error=ConnectionError(f"ollama at {SECRET} refused"))
    r = client.get("/ask", params={"query": "procurement"})
    assert r.status_code == 502 and r.json()["code"] == "llm_provider_error"
    assert r.json()["detail"].startswith("LLM provider error")
    assert_no_leak(r.json())

    class BrokenQueryEmbeddings(KeywordEmbeddings):
        def embed_query(self, text):
            raise RuntimeError(f"embedding endpoint {SECRET}")

    overrides.embedder = make_embedder(BrokenQueryEmbeddings())
    r = client.get("/ask", params={"query": "procurement"})
    assert r.status_code == 502 and r.json()["code"] == "embedding_provider_error"
    assert_no_leak(r.json())


# =========================================================================== 2. consistent error shape


@pytest.mark.parametrize("method, url", [
    ("get", "/ask?query=x&k=0"),
    ("get", "/ask"),
    ("get", "/ask?query=x&k=notanumber"),
    ("get", "/documents?limit=0"),
    ("get", "/documents?limit=201"),
    ("get", "/documents?offset=-1"),
    ("get", "/ingestion/jobs?limit=501"),
    ("get", "/ingestion/jobs?offset=-5"),
    ("get", "/cluster_summary?k=0"),
    ("post", "/add_docs"),
])
def test_validation_errors_use_detail_and_code(client, method, url):
    r = getattr(client, method)(url)
    assert r.status_code == 422
    body = r.json()
    assert_error_shape(body)
    assert body["code"] == "validation_error"
    assert body["detail"].startswith("Invalid request: ")
    assert body["errors"] and all(set(e) == {"loc", "msg", "type"} for e in body["errors"])
    assert "notanumber" not in json.dumps(body)  # submitted values are not echoed


def test_unexpected_500_is_generic_and_grants_no_cors_to_unknown_origins(client, monkeypatch, caplog):
    def boom(*a, **kw):
        raise RuntimeError(f"database file locked at {SECRET}")

    monkeypatch.setattr(queries, "pipeline_metrics", boom)
    with caplog.at_level(logging.ERROR):
        r = client.get("/ingestion/metrics", headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 500
    assert r.json() == {"detail": "Internal server error", "code": "internal_error"}
    # The web app is same-origin (proxied); other origins get no CORS grant, which also keeps the
    # custom-header CSRF check effective.
    assert r.headers.get("access-control-allow-origin") is None
    assert_no_leak(r.text)
    assert "secret-user" in caplog.text and "Traceback" in caplog.text


def test_framework_http_errors_use_detail_and_code(client):
    r = client.get("/no/such/route")
    assert r.status_code == 404 and r.json() == {"detail": "Not Found", "code": "not_found"}
    r = client.put("/documents")
    assert r.status_code == 405 and r.json()["code"] == "method_not_allowed"


def test_existing_application_error_codes_are_stable(client, settings):
    ok = upload(client, ("a.txt", DOC_TEXT, "text/plain")).json()
    cases = [
        (client.get("/documents/nope"), 404, "not_found"),
        (client.delete("/documents/nope"), 404, "not_found"),
        (client.post("/documents/nope/reindex"), 404, "not_found"),
        (client.get("/ingestion/jobs/nope"), 404, "not_found"),
        (client.post("/ingestion/jobs/nope/retry"), 404, "not_found"),
        (client.post(f"/ingestion/jobs/{ok['job_id']}/retry"), 409, "conflict"),
        (upload(client, ("x.exe", b"MZ", "application/octet-stream")), 400, "invalid_upload"),
        (upload(client, ("big.txt", b"a" * (settings.max_upload_bytes + 1), "text/plain")), 413, "file_too_large"),
        (upload(client, *[(f"f{i}.txt", b"x", "text/plain") for i in range(4)]), 400, "too_many_files"),
        (client.get("/ask", params={"query": "x", "k": 9}), 400, "k_too_large"),
        (client.get("/ask", params={"query": "   "}), 400, "query_required"),
    ]
    for response, status, code in cases:
        assert (response.status_code, response.json()["code"]) == (status, code), response.json()
        assert_error_shape(response.json())


def test_openapi_documents_error_responses(client):
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    assert {"400", "409", "413", "422", "500", "502"} <= set(paths["/add_docs"]["post"]["responses"])
    assert {"404", "409", "500"} <= set(paths["/ingestion/jobs/{job_id}/retry"]["post"]["responses"])
    assert {"404", "502", "500"} <= set(paths["/documents/{document_id}"]["delete"]["responses"])
    ref_422 = paths["/documents"]["get"]["responses"]["422"]["content"]["application/json"]["schema"]["$ref"]
    assert ref_422.endswith("/ValidationErrorResponse")
    assert set(spec["components"]["schemas"]["ErrorResponse"]["required"]) == {"detail", "code"}


# =========================================================================== 3. pagination


def _seed_documents(session, tenant_id, n, created_at=None):
    ensure_tenant(session, tenant_id)
    ids = []
    for i in range(n):
        doc = Document(tenant_id=tenant_id, filename=f"{tenant_id}-{i}.txt", active_key=f"{tenant_id}-{i}.txt",
                       file_type="txt", status=DocumentStatus.INDEXED)
        if created_at is not None:
            doc.created_at = created_at
        session.add(doc)
        session.flush()
        ids.append(doc.id)
    session.commit()
    return ids


def _seed_jobs(session, tenant_id, n, created_at=None):
    ensure_tenant(session, tenant_id)
    for _ in range(n):
        job = IngestionJob(tenant_id=tenant_id, job_type="upload", status=JobStatus.SUCCEEDED)
        if created_at is not None:
            job.created_at = created_at
        session.add(job)
    session.commit()


def _walk(client, url, key, limit, **params):
    seen, offset = [], 0
    while True:
        page = client.get(url, params={"limit": limit, "offset": offset, **params}).json()
        assert (page["limit"], page["offset"]) == (limit, offset)
        seen.append(page)
        if not page[key]:
            return seen
        offset += limit


def test_documents_pagination_limit_offset_total(client, session):
    _seed_documents(session, "default", 7)
    full = client.get("/documents").json()
    assert full["total"] == 7 and len(full["documents"]) == 7 and (full["limit"], full["offset"]) == (50, 0)

    pages = _walk(client, "/documents", "documents", limit=3)
    assert [len(p["documents"]) for p in pages] == [3, 3, 1, 0]
    assert all(p["total"] == 7 for p in pages)
    paged_ids = [d["id"] for p in pages for d in p["documents"]]
    assert paged_ids == [d["id"] for d in full["documents"]]  # same order, no gaps, no duplicates

    far = client.get("/documents", params={"offset": 100}).json()
    assert far["documents"] == [] and far["total"] == 7


def test_documents_pagination_respects_include_deleted(client):
    for name in ("a.txt", "b.txt", "c.txt"):
        upload(client, (name, f"{name} {DOC_TEXT.decode()}".encode(), "text/plain"))
    victim = client.get("/documents").json()["documents"][0]["id"]
    assert client.delete(f"/documents/{victim}").status_code == 200
    live = client.get("/documents", params={"limit": 1}).json()
    everything = client.get("/documents", params={"limit": 1, "include_deleted": True}).json()
    assert (live["total"], everything["total"]) == (2, 3)
    assert len(live["documents"]) == len(everything["documents"]) == 1


def test_pagination_order_is_deterministic_for_equal_timestamps(client, session):
    same = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ids = _seed_documents(session, "default", 6, created_at=same)
    _seed_jobs(session, "default", 6, created_at=same)
    docs = [d["id"] for p in _walk(client, "/documents", "documents", limit=4) for d in p["documents"]]
    assert docs == sorted(ids, reverse=True)  # tie broken by id, stable across pages
    jobs_a = [j["id"] for p in _walk(client, "/ingestion/jobs", "jobs", limit=4) for j in p["jobs"]]
    jobs_b = [j["id"] for p in _walk(client, "/ingestion/jobs", "jobs", limit=4) for j in p["jobs"]]
    assert jobs_a == jobs_b == sorted(jobs_a, reverse=True) and len(set(jobs_a)) == 6


def test_jobs_pagination_limit_offset_total(client, session):
    _seed_jobs(session, "default", 5)
    pages = _walk(client, "/ingestion/jobs", "jobs", limit=2)
    assert [len(p["jobs"]) for p in pages] == [2, 2, 1, 0]
    assert all(p["total"] == 5 for p in pages)
    ids = [j["id"] for p in pages for j in p["jobs"]]
    assert len(set(ids)) == 5
    assert client.get("/ingestion/jobs", params={"limit": 500}).status_code == 200


def test_pagination_never_returns_other_tenants(client, session):
    _seed_documents(session, "default", 3)
    other_docs = _seed_documents(session, "globex", 4)
    _seed_jobs(session, "default", 2)
    _seed_jobs(session, "globex", 5)
    docs = [d for p in _walk(client, "/documents", "documents", limit=2) for d in p["documents"]]
    assert len(docs) == 3 and {d["tenant_id"] for d in docs} == {"default"}
    assert client.get("/documents").json()["total"] == 3
    assert client.get("/documents", params={"include_deleted": True}).json()["total"] == 3
    jobs = client.get("/ingestion/jobs", params={"limit": 500}).json()
    assert jobs["total"] == 2 and len(jobs["jobs"]) == 2
    # Other tenants' records are invisible to every per-record endpoint too.
    for r in (client.get(f"/documents/{other_docs[0]}"), client.delete(f"/documents/{other_docs[0]}"),
              client.post(f"/documents/{other_docs[0]}/reindex")):
        assert r.status_code == 404 and r.json()["code"] == "not_found"
    other_job = session.scalars(select(IngestionJob.id).where(IngestionJob.tenant_id == "globex")).first()
    assert client.get(f"/ingestion/jobs/{other_job}").status_code == 404
    assert client.post(f"/ingestion/jobs/{other_job}/retry").status_code == 404


def test_pagination_happens_in_sql(session):
    _seed_documents(session, "default", 5)
    _seed_jobs(session, "default", 5)
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        docs, total = queries.list_documents(session, "default", limit=2, offset=1)
        jobs, jobs_total = queries.list_jobs(session, "default", limit=2, offset=1)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert (len(docs), total, len(jobs), jobs_total) == (2, 5, 2, 5)
    selects = [s for s in statements if "LIMIT" in s.upper()]
    assert len(selects) == 2 and all("OFFSET" in s.upper() for s in selects)
    assert sum("count(" in s.lower() for s in statements) == 2


# =========================================================================== 4. timestamps


def _all_timestamps(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.endswith("_at") and v is not None:
                yield k, v
            else:
                yield from _all_timestamps(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _all_timestamps(v)


def test_api_timestamps_are_utc_iso8601(client):
    before = datetime.now(timezone.utc)
    body = upload(client, ("a.txt", DOC_TEXT, "text/plain")).json()
    after = datetime.now(timezone.utc)
    doc_id, job_id = body["documents"][0]["document_id"], body["job_id"]
    payloads = [
        client.get("/documents").json(),
        client.get(f"/documents/{doc_id}").json(),
        client.get("/ingestion/jobs").json(),
        client.get(f"/ingestion/jobs/{job_id}").json(),
        client.post(f"/documents/{doc_id}/reindex").json(),
    ]
    stamps = [s for p in payloads for s in _all_timestamps(p)]
    assert len(stamps) > 15
    for key, value in stamps:
        assert value.endswith("Z"), (key, value)
        parsed = datetime.fromisoformat(value)
        assert parsed.utcoffset() == timedelta(0)
    # Not shifted: the document was created between `before` and `after` (UTC).
    created = datetime.fromisoformat(client.get(f"/documents/{doc_id}").json()["created_at"])
    assert before - timedelta(seconds=1) <= created <= after + timedelta(seconds=1)


def test_existing_naive_sqlite_timestamps_are_read_as_utc(client, session):
    """Rows written before this change hold naive UTC wall-clock text: tag as UTC, never shift.
    (Legacy SQLite data only: PostgreSQL columns are timestamptz and every write is UTC-aware.)"""
    if session.get_bind().dialect.name != "sqlite":
        pytest.skip("legacy naive timestamp text exists only in SQLite databases")
    doc_id = _seed_documents(session, "default", 1)[0]
    session.execute(text("UPDATE documents SET created_at = '2026-01-01 12:00:00.000000' WHERE id = :id"),
                    {"id": doc_id})
    session.commit()
    assert client.get(f"/documents/{doc_id}").json()["created_at"] == "2026-01-01T12:00:00Z"


def test_non_utc_values_are_converted_on_write(session):
    doc_id = _seed_documents(session, "default", 1)[0]
    doc = session.get(Document, doc_id)
    doc.deleted_at = datetime(2026, 1, 1, 17, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    session.commit()
    raw = session.execute(text("SELECT deleted_at FROM documents WHERE id = :id"), {"id": doc_id}).scalar_one()
    if session.get_bind().dialect.name == "sqlite":
        assert raw.startswith("2026-01-01 12:00:00")  # stored as UTC wall-clock text
    else:
        assert raw == datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)  # timestamptz: the same instant
    session.expire_all()
    assert session.get(Document, doc_id).deleted_at == datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def test_as_utc():
    naive = datetime(2026, 5, 1, 8, 0)
    assert as_utc(naive) == datetime(2026, 5, 1, 8, 0, tzinfo=timezone.utc)
    assert as_utc(datetime(2026, 5, 1, 8, 0, tzinfo=timezone(timedelta(hours=-4)))) == \
        datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
    assert as_utc(None) is None


# =========================================================================== 5. tenant-scoped aggregates


def _seed_other_tenant_vectors(session, index, embedder, n=3, model="other-tenant-model"):
    """A fully indexed document for tenant 'globex' living in the same collection."""
    ensure_tenant(session, "globex")
    doc = Document(tenant_id="globex", filename="globex.txt", active_key="globex.txt", file_type="txt",
                   status=DocumentStatus.INDEXED)
    session.add(doc)
    session.flush()
    version = DocumentVersion(document_id=doc.id, tenant_id="globex", version_number=1, content_hash="0" * 64,
                              size_bytes=1, original_filename="globex.txt", storage_path="", file_type="txt",
                              status=VersionStatus.INDEXED)
    session.add(version)
    session.flush()
    doc.current_version_id = version.id
    texts = [f"globex secret merger plan part {i}" for i in range(n)]
    for i, t in enumerate(texts):
        cid = f"globex{i:026d}"
        session.add(Chunk(id=cid, tenant_id="globex", document_id=doc.id, document_version_id=version.id,
                          chunk_index=i, text=t, text_hash=str(i), char_count=len(t)))
        session.flush()
        session.add(IndexRecord(chunk_id=cid, tenant_id="globex", document_id=doc.id,
                                document_version_id=version.id, collection_name=index.collection_name,
                                index_version=index.index_version, embedding_provider="test",
                                embedding_model=model, embedding_dim=7, status=IndexStatus.INDEXED))
        index.upsert([cid], [embedder.embed_query(t)], [t],
                     [{"tenant_id": "globex", "document_id": doc.id, "document_version_id": version.id}])
    session.commit()


def test_aggregate_statistics_are_tenant_scoped(client, session, index, embedder):
    upload(client, ("a.txt", DOC_TEXT, "text/plain"))
    own = client.get("/store_info").json()["vectors"]
    assert own > 0
    _seed_other_tenant_vectors(session, index, embedder, n=3)
    assert index.count() == own + 3  # the shared collection really does hold both tenants

    assert client.get("/store_info").json() == {"vectors": own}
    stats = client.get("/index/stats", params={"verify": True}).json()
    assert "chroma_vectors_all_tenants" not in stats
    assert stats["embedding_models"] == [{"model": TEST_MODEL, "dimensions": 256, "vectors": own}]
    assert stats["chroma_vectors"] == stats["sql_indexed_vectors"] == stats["served_vectors"] == own
    assert stats["consistent"] and stats["orphaned_in_chroma_count"] == 0
    assert stats["documents_by_status"] == {"indexed": 1}

    clusters = client.get("/cluster_summary", params={"k": 1}).json()["clusters"]
    assert sum(c["size"] for c in clusters) == own
    answer = client.get("/ask", params={"query": "globex secret merger plan", "k": 8}).json()
    assert all(s["metadata"]["tenant_id"] == "default" for s in answer["source_documents"])
    assert "globex" not in json.dumps(answer["source_documents"])
    metrics = client.get("/ingestion/metrics").json()
    assert metrics["jobs_total"] == 1


def test_cli_status_still_reports_global_count(session, index, embedder, settings, monkeypatch, capsys):
    """Operator tooling keeps the cross-tenant total; the API does not."""
    from smartdocs_ai import cli

    _seed_other_tenant_vectors(session, index, embedder, n=2)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr("smartdocs_ai.vector_store.get_vector_index", lambda: index)
    cli.main(["status"])
    out = capsys.readouterr().out
    assert '"chroma_vectors_all_tenants": 2' in out and '"chroma_vectors": 0' in out
