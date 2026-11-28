"""Chunk enrichment (PDF cleanup, section titles, contextual embeddings, small-passage merging),
answer-time section expansion and deterministic knowledge-area detection."""
from __future__ import annotations

from dataclasses import replace

from conftest import KeywordEmbeddings, make_embedder, upload
from langchain_core.documents import Document as LCDocument

from smartdocs_ai import main
from smartdocs_ai.chunking import (
    build_chunks,
    chunking_strategy,
    clean_pdf_pages,
    contextual_text,
    document_title,
    looks_like_heading,
)
from smartdocs_ai.config import get_settings


def pdf_page(n: int, body: str, chapter: str) -> LCDocument:
    text = f"ACME Platform Guide\n{chapter}\n{n}\n\n{body}\n\nConfidential - internal use\nPage {n} of 6"
    return LCDocument(page_content=text, metadata={"page": n - 1})


PAGES = [
    pdf_page(1, "Introduction\n\nThe platform hosts billing and identity services for every region of the company.", "Overview"),
    pdf_page(2, "Contents\nIntroduction ........................ 1\nDeployment ........................ 4", "Overview"),
    pdf_page(3, "The gateway's routing table is rebuilt nightly; the opera-\ntors review the diff before it is applied in\nproduction.", "Overview"),
    pdf_page(4, "Deployment\n\nReleases go out every Tuesday after the change board approves the ticket.", "Operations"),
    pdf_page(5, "Rollbacks follow the runbook and are announced in the operations channel within ten minutes.", "Operations"),
    pdf_page(6, "Ada�s new scheduler shares queues between tenants without starving small jobs.", "Operations"),
]


def test_pdf_cleanup_removes_page_furniture_and_repairs_text():
    cleaned = clean_pdf_pages(PAGES)
    joined = "\n".join(p.page_content for p in cleaned.pages)
    for furniture in ("ACME Platform Guide", "Confidential - internal use", "Page 3 of 6"):
        assert furniture not in joined
    assert "\n3\n" not in joined  # bare page numbers
    assert "Introduction … 1" in joined  # dot leaders collapsed
    assert "the operators review the diff before it is applied in production." in joined  # hyphen + soft wraps
    assert "Ada’s new scheduler" in joined  # U+FFFD contraction repaired
    # Running heads that change between chapters are kept as section context per page.
    assert cleaned.running_titles == ["Overview", "Overview", "Overview", "Operations", "Operations", "Operations"]


def test_heading_detection_and_titles():
    assert looks_like_heading("Deployment Process")
    assert looks_like_heading("3.2 Memory Subsystem")
    assert not looks_like_heading("Releases go out every Tuesday.")
    assert not looks_like_heading("Figure 5. Ada Streaming Multiprocessor")
    assert not looks_like_heading("Introduction … 4")
    assert document_title([LCDocument(page_content="x", metadata={"title": "Platform Guide"})], "a.pdf") == "Platform Guide"
    assert document_title([LCDocument(page_content="# Access Policy\nbody")], "x.md") == "Access Policy"
    assert document_title([LCDocument(page_content="lower case text only")], "vendor_onboarding-v2.txt") == "vendor onboarding v2"
    assert contextual_text("Guide", "Deployment", "Body") == "Guide — Deployment\n\nBody"


def test_pdf_passages_get_sections_and_context_but_keep_canonical_text(settings):
    s = replace(settings, child_min_tokens=0)
    result = build_chunks(PAGES, document_version_id="v1", settings=s, file_type="pdf", title="ACME Platform Guide")
    by_text = {c.text.split()[0]: c for c in result.accepted}
    deploy = next(c for c in result.accepted if "Releases go out" in c.text)
    assert deploy.section_title == "Deployment"
    rollback = next(c for c in result.accepted if "Rollbacks" in c.text)
    assert rollback.section_title in {"Deployment", "Operations"}
    assert all(c.section_title for c in result.accepted)
    assert deploy.embed_text.startswith("ACME Platform Guide — Deployment\n\n")
    assert "ACME Platform Guide" not in deploy.text  # stored text stays canonical
    assert by_text


def test_tiny_passages_are_merged_with_exact_offsets(settings):
    tails = ["Gateway retries are capped.", "Queues drain nightly.", "Keys rotate monthly.", "Logs expire quickly."]
    pages = [LCDocument(page_content=t, metadata={"page": i}) for i, t in enumerate(tails)]
    merged = build_chunks(pages, document_version_id="v", settings=replace(settings, child_min_tokens=12),
                          file_type="pdf", title=None)
    plain = build_chunks(pages, document_version_id="v", settings=replace(settings, child_min_tokens=0),
                         file_type="pdf", title=None)
    assert len(merged.accepted) < len(plain.accepted)
    assert any(c.page_end and c.page_end > c.page for c in merged.accepted)  # a merged passage spans pages
    assert chunking_strategy(replace(settings, child_min_tokens=12)) != chunking_strategy(replace(settings, child_min_tokens=0))


class RecordingEmbeddings(KeywordEmbeddings):
    def __init__(self):
        super().__init__()
        self.texts: list[str] = []

    def embed_documents(self, texts):
        self.texts.extend(texts)
        return super().embed_documents(texts)


def test_ingestion_embeds_context_and_stores_titles(client, overrides, session):
    from sqlalchemy import select

    from smartdocs_ai.db.models import Chunk, DocumentVersion

    recorder = RecordingEmbeddings()
    overrides.embedder = make_embedder(recorder)
    text = "# Access Policy\n\n## Passwords\n\n" + "Passwords rotate after any suspected compromise. " * 6
    body = upload(client, ("access.md", text.encode(), "text/markdown")).json()
    vid = body["documents"][0]["document_version_id"]
    assert session.get(DocumentVersion, vid).title == "Access Policy"
    assert recorder.texts and all(t.startswith("Access Policy — ") for t in recorder.texts)
    stored = list(session.scalars(select(Chunk.text).where(Chunk.document_version_id == vid)))
    assert not any(t.startswith("Access Policy —") for t in stored)


def test_answers_expand_passages_to_their_section(client, overrides, settings):
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, answer_context="parent")
    text = ("Network policy. Firewalls deny inbound traffic by default. "
            "Exceptions need a ticket approved by the security team. " * 3)
    upload(client, ("network.txt", text.encode(), "text/plain"))
    body = client.get("/ask", params={"query": "firewall inbound exceptions ticket", "k": 4}).json()
    first = body["source_documents"][0]
    assert first["metadata"]["context"] in {"parent", "window"}
    assert len(first["metadata"]["matched_chunk_ids"]) >= 1
    assert len(body["source_documents"]) <= 4
    assert len(first["content"]) >= max(len(s["content"]) for s in body["source_documents"][1:] or [first])
    assert body["trace"]["excerpts"] == len(body["source_documents"])


def test_knowledge_areas_name_the_domains_of_question_and_answer(client, login_as):
    sec = next(d for d in client.get("/taxonomy/domains").json()["domains"] if d["key"] == "security_and_compliance")
    iam = next(d for d in client.get("/taxonomy/domains").json()["domains"] if d["key"].endswith("identity_and_access_management"))
    doc = upload(client, ("iam.txt", ("Access reviews for privileged accounts happen quarterly. " * 4).encode(),
                          "text/plain")).json()["documents"][0]["document_id"]
    client.patch(f"/documents/{doc}/classification", json={"domains": [{"domain_id": iam["id"]}]})

    body = client.get("/ask", params={"query": "What does our IAM policy say about privileged access reviews?"}).json()
    detected = body["knowledge_areas"]["detected"]
    assert detected[0]["name"] == "Identity and access management" and detected[0]["matched"] == "iam"
    assert detected[0]["path"] == ["Security & Compliance", "Identity and access management"]
    assert [s["name"] for s in body["knowledge_areas"]["sources"]] == ["Identity and access management"]

    body = client.get("/ask", params={"query": "Which compliance audits are due?"}).json()
    assert [d["name"] for d in body["knowledge_areas"]["detected"]] == ["Security & Compliance"]  # via alias

    scoped = client.get("/ask", params={"query": "privileged accounts", "domain_id": sec["id"]}).json()
    assert scoped["knowledge_areas"]["scope"]["name"] == "Security & Compliance"
    assert {s["metadata"]["document_id"] for s in scoped["source_documents"]} == {doc}
    other = next(d for d in client.get("/taxonomy/domains").json()["domains"] if d["key"] == "business")
    assert client.get("/ask", params={"query": "privileged accounts", "domain_id": other["id"]}).json()["source_documents"] == []

    # Domains are taxonomy labels, not access rights: a member who may read nothing still sees the
    # domain the question is about, but no document, excerpt or source domain from it.
    member = login_as("uma@example.com")
    body = member.get("/ask", params={"query": "What does our IAM policy say?"}).json()
    assert [d["name"] for d in body["knowledge_areas"]["detected"]] == ["Identity and access management"]
    assert body["source_documents"] == [] and body["knowledge_areas"]["sources"] == []
    scoped = member.get("/ask", params={"query": "privileged accounts", "domain_id": sec["id"]})
    assert scoped.status_code == 200 and scoped.json()["source_documents"] == []  # a scope only narrows
