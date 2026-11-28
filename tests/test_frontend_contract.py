"""Phase 2 contract additions used by the React frontend: /system/info, document search and status
filters, job status filter, and paginated chunk previews."""
from __future__ import annotations

import json

from conftest import upload
from smartdocs_ai.db import ensure_tenant
from smartdocs_ai.db.models import Document, DocumentStatus, IngestionJob, JobStatus

TEXT = "Vendor onboarding requires the registration form and a compliance review. " * 12


def test_system_info_exposes_limits_and_models_but_no_secrets(client, settings):
    info = client.get("/system/info").json()
    assert info["tenant_id"] == "default"
    assert info["index_version"] == settings.index_version
    assert info["collection"] == settings.chroma_collection
    assert info["ingestion_mode"] == "inline"  # the test settings; the default is "worker"
    assert info["chunking_strategy"] == "parent_child:parent=60:parent_overlap=0:child=24:child_overlap=4:tokens=approx_v1:clean=v1:ctx=v1:sections=v1"
    assert info["chunking"]["mode"] == "parent_child"
    assert (info["chunking"]["parent_tokens"], info["chunking"]["child_tokens"]) == (60, 24)
    assert info["viewer"]["actor"] == "tester@example.com" and info["viewer"]["role"] == "tenant_admin"
    assert {"manage_users", "manage_access", "manage_taxonomy", "view_all_queries"} <= set(info["viewer"]["permissions"])
    limits = info["limits"]
    assert limits["max_upload_bytes"] == settings.max_upload_bytes
    assert limits["max_files_per_request"] == settings.max_files_per_request
    assert limits["supported_extensions"] == [".csv", ".md", ".pdf", ".txt"]
    assert (limits["max_top_k"], limits["default_top_k"]) == (settings.max_top_k, 3)
    blob = json.dumps(info).lower()
    for forbidden in (str(settings.data_dir).lower(), "sqlite", "chroma_persist", "api_key", "http://", "https://"):
        assert forbidden not in blob


def _seed(session, tenant, names, status=DocumentStatus.INDEXED):
    ensure_tenant(session, tenant)
    for n in names:
        session.add(Document(tenant_id=tenant, filename=n, active_key=n, file_type=n.rsplit(".", 1)[1], status=status))
    session.commit()


def test_document_search_is_case_insensitive_literal_and_tenant_scoped(client, session):
    _seed(session, "default", ["Vendor_Onboarding.pdf", "vendor-policy.txt", "payroll.csv", "100%_done.md"])
    _seed(session, "globex", ["vendor_secret.pdf"])

    def names(**params):
        body = client.get("/documents", params=params).json()
        return body["total"], sorted(d["filename"] for d in body["documents"])

    assert names(q="VENDOR") == (2, ["Vendor_Onboarding.pdf", "vendor-policy.txt"])
    assert names(q="%") == (1, ["100%_done.md"])  # wildcards are literal
    assert names(q="r_o") == (1, ["Vendor_Onboarding.pdf"])  # "_" is literal, not "any char"
    assert names(q="secret") == (0, [])  # other tenant invisible
    assert names(q="   ") == (4, sorted(["Vendor_Onboarding.pdf", "vendor-policy.txt", "payroll.csv", "100%_done.md"]))
    assert client.get("/documents", params={"q": "x" * 201}).json()["code"] == "validation_error"


def test_document_status_filter(client, session):
    _seed(session, "default", ["ok.txt"])
    _seed(session, "default", ["bad.txt"], status=DocumentStatus.FAILED)
    _seed(session, "default", ["gone.txt"], status=DocumentStatus.DELETED)
    get = lambda **p: sorted(d["filename"] for d in client.get("/documents", params=p).json()["documents"])
    assert get(status="failed") == ["bad.txt"]
    assert get(status="deleted") == ["gone.txt"]  # explicit status wins over include_deleted=false
    assert get() == ["bad.txt", "ok.txt"]
    bad = client.get("/documents", params={"status": "nonsense"})
    assert bad.status_code == 422 and bad.json()["code"] == "validation_error"


def test_job_status_filter(client, session):
    ensure_tenant(session, "globex")
    for tenant, status in [("default", JobStatus.SUCCEEDED), ("default", JobStatus.FAILED),
                           ("default", JobStatus.FAILED), ("globex", JobStatus.FAILED)]:
        session.add(IngestionJob(tenant_id=tenant, job_type="upload", status=status))
    session.commit()
    failed = client.get("/ingestion/jobs", params={"status": "failed"}).json()
    assert failed["total"] == 2 and {j["status"] for j in failed["jobs"]} == {"failed"}
    assert client.get("/ingestion/jobs").json()["total"] == 3


def test_document_chunks_are_paginated_in_order(client):
    body = upload(client, ("vendor.txt", TEXT.encode(), "text/plain")).json()
    doc_id = body["documents"][0]["document_id"]
    detail = client.get(f"/documents/{doc_id}").json()
    first = client.get(f"/documents/{doc_id}/chunks", params={"limit": 2}).json()
    assert first["document_version_id"] == detail["current_version_id"]
    assert first["version_number"] == 1
    assert first["total"] == detail["chunk_count"] > 2
    rest = client.get(f"/documents/{doc_id}/chunks", params={"limit": 200, "offset": 2}).json()
    indexes = [c["chunk_index"] for c in first["chunks"] + rest["chunks"]]
    assert indexes == list(range(first["total"]))
    assert all("Vendor onboarding" in c["text"] or c["text"] for c in first["chunks"])
    assert set(first["chunks"][0]) == {
        "id", "chunk_index", "text", "char_count", "start_index", "page", "row", "chunk_level", "parent_chunk_id",
        "position_in_parent", "end_index", "page_end", "token_count", "section_title",
    }
    assert first["chunks"][0]["chunk_level"] == "child" and first["chunks"][0]["parent_chunk_id"]


def test_document_chunks_for_specific_version_and_tenant_isolation(client, session):
    v1 = upload(client, ("notes.txt", b"first version text about budgets", "text/plain")).json()
    upload(client, ("notes.txt", b"second version text about travel", "text/plain"))
    doc_id = v1["documents"][0]["document_id"]
    old = client.get(f"/documents/{doc_id}/chunks", params={"version_id": v1["documents"][0]["document_version_id"]})
    current = client.get(f"/documents/{doc_id}/chunks").json()
    assert "budgets" in old.json()["chunks"][0]["text"] and old.json()["version_number"] == 1
    assert "travel" in current["chunks"][0]["text"] and current["version_number"] == 2
    assert client.get(f"/documents/{doc_id}/chunks", params={"version_id": "nope"}).status_code == 404

    _seed(session, "globex", ["other.txt"])
    other = session.query(Document).filter_by(tenant_id="globex").one()
    r = client.get(f"/documents/{other.id}/chunks")
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_deleted_document_has_no_chunks(client):
    doc_id = upload(client, ("a.txt", TEXT.encode(), "text/plain")).json()["documents"][0]["document_id"]
    client.delete(f"/documents/{doc_id}")
    body = client.get(f"/documents/{doc_id}/chunks").json()
    assert body["total"] == 0 and body["chunks"] == []


def test_concurrent_first_requests_build_one_vector_index_and_embedder(monkeypatch, settings):
    """Regression: the dashboard fires parallel requests on first load. Two threads building two
    Chroma clients for one path broke Chroma ("Could not connect to tenant default_tenant")."""
    import threading
    import time

    from smartdocs_ai import embedding, vector_store

    built = {"index": 0, "embedder": 0}

    class SlowIndex:
        def __init__(self, **kwargs):
            built["index"] += 1
            time.sleep(0.05)

    def slow_embeddings(_settings):
        built["embedder"] += 1
        time.sleep(0.05)
        return object()

    monkeypatch.setattr(vector_store, "VectorIndex", SlowIndex)
    monkeypatch.setattr(vector_store, "get_settings", lambda: settings)
    monkeypatch.setattr(embedding, "build_embeddings", slow_embeddings)
    monkeypatch.setattr(embedding, "get_settings", lambda: settings)
    vector_store._build_vector_index.cache_clear()
    embedding._build_embedding_service.cache_clear()
    try:
        results: list = []
        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            results.append((vector_store.get_vector_index(), embedding.get_embedding_service()))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert built == {"index": 1, "embedder": 1}
        assert len({id(r[0]) for r in results}) == 1 and len({id(r[1]) for r in results}) == 1
    finally:
        vector_store._build_vector_index.cache_clear()
        embedding._build_embedding_service.cache_clear()
