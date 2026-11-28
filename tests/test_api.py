"""Characterization tests for the public HTTP API.

These pin the response contract that existing clients (and the React frontend)
rely on: ``/add_docs``, ``/ask``, ``/store_info`` and ``/cluster_summary``.
"""
from __future__ import annotations

from conftest import TEST_MODEL, RecordingLLM, make_pdf, upload

from smartdocs_ai.db import ensure_tenant
from smartdocs_ai.db.models import Document, DocumentStatus
from smartdocs_ai.rag_pipeline import NO_CONTEXT_ANSWER

POLICY = (
    "Vacation policy: employees accrue twenty vacation days per year. "
    "Unused vacation days roll over to the next year up to a maximum of five days."
)
SECURITY = (
    "Security guidelines: passwords must be rotated every ninety days and "
    "multi factor authentication is mandatory for VPN access."
)


def stored_files(settings):
    return sorted(p for p in settings.data_dir.rglob("*") if p.is_file()) if settings.data_dir.exists() else []


# --------------------------------------------------------------------------- /store_info


def test_store_info_empty(client):
    r = client.get("/store_info")
    assert r.status_code == 200
    assert r.json() == {"vectors": 0}


# --------------------------------------------------------------------------- /add_docs


def test_upload_text_markdown_csv_and_pdf(client, settings):
    r = upload(
        client,
        ("policy.txt", POLICY.encode(), "text/plain"),
        ("security.md", SECURITY.encode(), "text/markdown"),
        ("people.csv", b"name,team\nAda,Platform\nGrace,Compilers\n", "text/csv"),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["uploaded"] == ["policy.txt", "security.md", "people.csv"]  # original key preserved
    assert body["failed"] == []
    assert body["job_status"] == "succeeded"
    assert [d["outcome"] for d in body["documents"]] == ["created"] * 3
    assert all(d["version_number"] == 1 for d in body["documents"])

    r = upload(client, ("handbook.pdf", make_pdf(["Welcome aboard", "Expense reports"]), "application/pdf"))
    assert r.status_code == 200, r.text
    assert r.json()["uploaded"] == ["handbook.pdf"]

    # Files are stored per tenant / document / version.
    assert sorted(p.name for p in stored_files(settings)) == ["handbook.pdf", "people.csv", "policy.txt", "security.md"]
    for p in stored_files(settings):
        rel = p.relative_to(settings.data_dir).parts
        assert rel[0] == "default" and rel[2] == "v1"
    assert client.get("/store_info").json()["vectors"] > 0


def test_same_filename_new_content_creates_new_version(client, settings):
    """Phase 1 change: previously stored as notes_1.txt (a separate document)."""
    first = upload(client, ("notes.txt", b"first version", "text/plain")).json()
    second = upload(client, ("notes.txt", b"second version", "text/plain")).json()
    assert first["uploaded"] == second["uploaded"] == ["notes.txt"]
    assert second["documents"][0]["outcome"] == "new_version"
    assert second["documents"][0]["version_number"] == 2
    assert second["documents"][0]["document_id"] == first["documents"][0]["document_id"]
    contents = sorted(p.read_bytes() for p in stored_files(settings))
    assert contents == [b"first version", b"second version"]  # both versions kept on disk


def test_missing_files_field_is_422(client):
    assert client.post("/add_docs").status_code == 422


def test_unsupported_extension_rejected(client, settings):
    r = upload(client, ("malware.exe", b"MZ...", "application/octet-stream"))
    assert r.status_code == 400
    assert "Unsupported file type" in r.json()["detail"]
    assert stored_files(settings) == []


def test_path_traversal_is_neutralised(client, settings, tmp_path):
    evils = ("../../escape.txt", "..\\..\\escape.txt", "/etc/escape.txt", "C:\\Windows\\escape.txt")
    for n, evil in enumerate(evils):
        r = upload(client, (evil, f"harmless text {n}".encode(), "text/plain"))
        assert r.status_code == 200, (evil, r.text)
        assert r.json()["uploaded"] == ["escape.txt"]
    assert not (tmp_path / "escape.txt").exists()
    assert not (tmp_path.parent / "escape.txt").exists()
    root = settings.data_dir.resolve()
    files = stored_files(settings)
    assert len(files) == len(evils)  # one document, four versions
    assert all(root in p.resolve().parents for p in files)


def test_dot_only_filename_rejected(client):
    assert upload(client, ("..", b"x", "text/plain")).status_code == 400


def test_oversized_file_rejected_with_413(client, settings):
    big = b"a" * (settings.max_upload_bytes + 1)
    r = upload(client, ("big.txt", big, "text/plain"))
    assert r.status_code == 413
    assert r.json()["code"] == "file_too_large"
    assert stored_files(settings) == []


def test_empty_file_rejected(client):
    r = upload(client, ("empty.txt", b"", "text/plain"))
    assert r.status_code == 400
    assert "empty" in r.json()["detail"]


def test_too_many_files_rejected(client, settings):
    files = [(f"f{i}.txt", b"text", "text/plain") for i in range(settings.max_files_per_request + 1)]
    r = upload(client, *files)
    assert r.status_code == 400
    assert "Too many files" in r.json()["detail"]


def test_fake_pdf_rejected(client):
    r = upload(client, ("fake.pdf", b"not really a pdf", "application/pdf"))
    assert r.status_code == 400
    assert "not a valid PDF" in r.json()["detail"]


def test_corrupt_pdf_alone_is_400_with_job_reference(client):
    r = upload(client, ("broken.pdf", b"%PDF-1.4\ngarbage without structure", "application/pdf"))
    assert r.status_code == 400, r.text
    body = r.json()
    assert body["code"] == "parse_failed"
    assert "corrupt" in body["detail"]
    assert client.get(f"/ingestion/jobs/{body['job_id']}").json()["status"] == "failed"
    assert client.get("/store_info").json() == {"vectors": 0}


def test_corrupt_pdf_in_batch_is_partial_failure(client):
    """Phase 1 change: Phase 0.1 rolled back the whole batch; now good files are kept and failures tracked."""
    r = upload(
        client,
        ("good.txt", b"perfectly fine", "text/plain"),
        ("broken.pdf", b"%PDF-1.4\ngarbage without structure", "application/pdf"),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["uploaded"] == ["good.txt"]
    assert body["failed"] == ["broken.pdf"]
    assert body["job_status"] == "partially_failed"
    broken = body["documents"][1]
    assert broken["status"] == "failed" and broken["error_code"] == "parse_failed"
    assert client.get("/store_info").json()["vectors"] == 1


def test_non_utf8_text_rejected(client):
    r = upload(client, ("latin.txt", "café".encode("latin-1"), "text/plain"))
    assert r.status_code == 400
    assert "UTF-8" in r.json()["detail"]


# --------------------------------------------------------------------------- /ask


def test_ask_requires_query(client):
    assert client.get("/ask").status_code == 422
    r = client.get("/ask", params={"query": "   "})
    assert r.status_code == 400
    assert r.json()["detail"] == "Query is required"
    assert r.json()["code"] == "query_required"


def test_ask_rejects_invalid_k(client, settings):
    assert client.get("/ask", params={"query": "x", "k": 0}).status_code == 422
    assert client.get("/ask", params={"query": "x", "k": settings.max_top_k + 1}).status_code == 400


def test_ask_on_empty_store_does_not_call_llm(client, llm):
    r = client.get("/ask", params={"query": "anything?"})
    assert r.status_code == 200
    body = r.json()
    assert body.pop("query_id") and body.pop("trace")["retrieved"] == 0
    assert body.pop("knowledge_areas") == {"detected": [], "sources": [], "scope": None}
    assert body.pop("domain_id") is None
    assert body.pop("clarification") is None  # nothing to clarify against: there are no documents
    assert body.pop("evidence")["sufficient"] is False
    assert body.pop("intent")["type"] == "factual"
    assert body.pop("graph") is None  # an ordinary question never touches the knowledge graph
    assert body.pop("conversation_id") is None and body.pop("follow_up") is None  # a one-off question, not a chat
    assert body == {
        "query": "anything?",
        "answer": NO_CONTEXT_ANSWER,
        "citations": [],
        "sources": [],
        "source_documents": [],
        "document_ids": [],
    }
    assert llm.calls == []


def test_ask_returns_answer_with_real_sources(client, llm):
    upload(
        client,
        ("policy.txt", POLICY.encode(), "text/plain"),
        ("security.txt", SECURITY.encode(), "text/plain"),
    )
    r = client.get("/ask", params={"query": "How many vacation days do employees accrue?", "k": 1})
    assert r.status_code == 200, r.text
    body = r.json()

    # Original contract keys are preserved.
    assert body["query"] == "How many vacation days do employees accrue?"
    assert body["answer"] == "Fake answer [1]"
    assert body["sources"] == ["policy.txt"]
    assert body["citations"] == [1]
    assert body["document_ids"] == []

    # Additive field: the exact chunks given to the LLM, with precise metadata.
    [doc] = body["source_documents"]
    assert doc["rank"] == 1
    assert "twenty vacation days" in doc["content"]
    assert isinstance(doc["distance"], float)
    meta = doc["metadata"]
    assert meta["source"] == "policy.txt"
    assert meta["original_filename"] == "policy.txt"
    assert meta["file_type"] == "txt"
    assert meta["tenant_id"] == "default"
    assert meta["chunk_index"] == 0
    assert meta["start_index"] == 0
    assert meta["version_number"] == 1
    assert meta["index_version"] == "v2"
    assert meta["embedding_model"] == TEST_MODEL
    assert len(meta["chunk_id"]) == 32
    detail = client.get(f"/documents/{meta['document_id']}").json()
    assert detail["current_version_id"] == meta["document_version_id"]

    # The LLM saw exactly the retrieved context and the question.
    assert len(llm.calls) == 1
    assert "twenty vacation days" in llm.last_prompt
    assert "multi factor" not in llm.last_prompt
    assert "How many vacation days" in llm.last_prompt


def test_ask_respects_k_and_orders_by_relevance(client):
    upload(
        client,
        ("policy.txt", POLICY.encode(), "text/plain"),
        ("security.txt", SECURITY.encode(), "text/plain"),
    )
    body = client.get("/ask", params={"query": "password rotation for VPN security", "k": 2}).json()
    assert len(body["sources"]) == 2
    assert body["sources"][0] == "security.txt"
    distances = [d["distance"] for d in body["source_documents"]]
    assert distances == sorted(distances)


def test_ask_reports_pdf_page_numbers(client):
    pdf = make_pdf(["Onboarding checklist for new hires", "Expense reimbursement requires receipts"])
    upload(client, ("handbook.pdf", pdf, "application/pdf"))
    body = client.get("/ask", params={"query": "expense reimbursement receipts", "k": 1}).json()
    meta = body["source_documents"][0]["metadata"]
    assert meta["source"] == "handbook.pdf"
    assert meta["page"] == 2  # 1-based
    assert meta["total_pages"] == 2


def test_ask_reports_csv_rows(client):
    upload(client, ("people.csv", b"name,team\nAda,Platform\nGrace,Compilers\n", "text/csv"))
    body = client.get("/ask", params={"query": "Grace Compilers", "k": 1}).json()
    meta = body["source_documents"][0]["metadata"]
    assert meta["source"] == "people.csv"
    assert meta["row"] == 2


def test_ask_llm_failure_returns_502(client, overrides):
    upload(client, ("policy.txt", POLICY.encode(), "text/plain"))
    overrides.llm = RecordingLLM(error=ConnectionError("ollama unreachable"))
    r = client.get("/ask", params={"query": "vacation"})
    assert r.status_code == 502
    assert "LLM provider error" in r.json()["detail"]
    assert r.json()["code"] == "llm_provider_error"


def _doc_ids(client) -> dict[str, str]:
    return {d["filename"]: d["id"] for d in client.get("/documents").json()["documents"]}


def test_ask_can_be_restricted_to_documents(client, llm):
    upload(client, ("policy.txt", POLICY.encode(), "text/plain"), ("security.txt", SECURITY.encode(), "text/plain"))
    ids = _doc_ids(client)
    # Unrestricted, the vacation question retrieves the policy; restricted, only security passages.
    body = client.get("/ask", params={"query": "How many vacation days?", "k": 5, "document_id": ids["security.txt"]}).json()
    assert body["sources"] and set(body["sources"]) == {"security.txt"}
    assert body["document_ids"] == [ids["security.txt"]]
    assert "twenty vacation days" not in llm.last_prompt

    both = client.get("/ask", params=[("query", "vacation"), ("k", 5),
                                      ("document_id", ids["policy.txt"]), ("document_id", ids["security.txt"]),
                                      ("document_id", ids["policy.txt"])]).json()
    assert set(both["sources"]) == {"policy.txt", "security.txt"}
    assert both["document_ids"] == [ids["policy.txt"], ids["security.txt"]]  # de-duplicated, order kept


def test_ask_restricted_to_unknown_deleted_or_foreign_document_is_404(client, session, llm):
    upload(client, ("policy.txt", POLICY.encode(), "text/plain"), ("security.txt", SECURITY.encode(), "text/plain"))
    ids = _doc_ids(client)
    client.delete(f"/documents/{ids['security.txt']}")
    ensure_tenant(session, "globex")
    foreign = Document(tenant_id="globex", filename="x.txt", active_key="x.txt", file_type="txt", status=DocumentStatus.INDEXED)
    session.add(foreign)
    session.commit()
    for bad in ("nope", ids["security.txt"], foreign.id):
        r = client.get("/ask", params=[("query", "vacation"), ("document_id", ids["policy.txt"]), ("document_id", bad)])
        assert r.status_code == 404 and r.json() == {"detail": "Document not found", "code": "not_found", "document_id": bad}
    assert llm.calls == []


def test_ask_limits_number_of_documents(client):
    r = client.get("/ask", params=[("query", "x")] + [("document_id", f"d{i}") for i in range(21)])
    assert r.status_code == 422 and r.json()["code"] == "validation_error"


def test_cited_ranks_reports_only_real_citations():
    from smartdocs_ai.rag_pipeline import cited_ranks
    assert cited_ranks("A [2]. B [1][3]. C [2, 1]. D [7]. E [0].", 3) == [2, 1, 3]
    assert cited_ranks("No citations here.", 3) == []
    assert cited_ranks("Year [2024] is not a citation", 3) == []


# --------------------------------------------------------------------------- /cluster_summary


def test_cluster_summary_empty(client):
    r = client.get("/cluster_summary")
    assert r.status_code == 200
    assert r.json() == {"clusters": []}


def test_cluster_summary_shape(client):
    upload(
        client,
        ("policy.txt", POLICY.encode(), "text/plain"),
        ("security.txt", SECURITY.encode(), "text/plain"),
    )
    clusters = client.get("/cluster_summary", params={"k": 2, "labels": 3}).json()["clusters"]
    assert 1 <= len(clusters) <= 2
    for c in clusters:
        assert set(c) == {"cluster", "size", "labels", "sources"}
        assert len(c["labels"]) <= 3
    assert sum(c["size"] for c in clusters) == client.get("/store_info").json()["vectors"]
    assert sorted({s for c in clusters for s in c["sources"]}) == ["policy.txt", "security.txt"]
