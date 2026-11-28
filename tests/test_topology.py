"""Service topology: statuses come from live probes and recorded activity, failures are attributed
to the component they happened in, optional components are told apart from failed ones, and
everything is tenant-scoped."""
from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import make_pdf, upload
from fastapi.testclient import TestClient

from smartdocs_ai import hybrid, main
from smartdocs_ai.config import get_settings
from smartdocs_ai.health import ProbeResult, failed_component
from smartdocs_ai.worker import Worker

DOC = "# Runbook\n\nThe Billing Service depends on the Ledger Database. Restart the billing pods with care.\n"


@pytest.fixture
def llm_probe(app_overrides):
    state = {"probe": ProbeResult(True, "Ollama reachable, llama3.2 available", 3)}
    main.app.dependency_overrides[main.get_llm_probe] = lambda: state["probe"]
    return state


def topology(client) -> dict:
    r = client.get("/system/topology")
    assert r.status_code == 200, r.text
    return r.json()


def nodes(body) -> dict:
    return {n["id"]: n for n in body["nodes"]}


def edges(body) -> dict:
    return {e["id"]: e for e in body["edges"]}


def test_fresh_workspace_reports_live_checks_and_idle_or_inactive_components(client, llm_probe):
    body = topology(client)
    n = nodes(body)
    assert {"frontend", "api", "auth", "worker", "extraction", "embedding", "chroma", "database", "orchestration",
            "dense", "bm25", "rrf", "graph", "llm", "answer"} == set(n)
    assert n["database"]["status"] == "ok" and any(c["label"] == "Schema revision" and c["status"] == "ok"
                                                    for c in n["database"]["checks"])
    assert n["embedding"]["status"] == "ok" and "dimensional vector" in n["embedding"]["summary"]  # real embed call
    assert n["chroma"]["status"] == "ok" and n["llm"]["status"] == "ok"
    # Nothing has run yet: required components are idle, optional ones inactive - neither is a failure.
    assert n["extraction"]["status"] == "idle" and n["answer"]["status"] == "idle"
    assert n["worker"]["status"] == "inactive" and "INGESTION_MODE=inline" in n["worker"]["summary"]
    assert n["graph"]["status"] == "inactive" and n["graph"]["optional"] is True
    assert not any(x["status"] == "down" for x in body["nodes"])
    e = edges(body)
    assert e["i:api-extraction"]["enabled"] and not e["i:api-worker"]["enabled"]  # inline mode
    assert all(edge["traffic"] == 0 for edge in body["edges"])


def test_activity_turns_components_green_and_counts_traffic(client, llm_probe):
    assert upload(client, ("runbook.md", DOC.encode(), "text/markdown")).status_code == 200
    assert client.get("/ask", params={"query": "How do I restart the billing pods?"}).status_code == 200
    assert client.get("/ask", params={"query": "How is the Billing Service connected to the Ledger Database?"}).status_code == 200
    body = topology(client)
    n, e = nodes(body), edges(body)
    for comp in ("extraction", "embedding", "chroma", "orchestration", "dense", "answer", "llm", "graph"):
        assert n[comp]["status"] == "ok", (comp, n[comp])
    assert e["q:frontend-api"]["traffic"] == 2 and e["q:answer-llm"]["traffic"] >= 1
    assert e["i:extraction-database"]["traffic"] == 1 and e["i:extraction-graph"]["traffic"] == 1
    assert e["q:orchestration-graph"]["traffic"] >= 1


def test_llm_outage_is_red_with_the_failure_listed(client, llm_probe, overrides):
    upload(client, ("runbook.md", DOC.encode(), "text/markdown"))
    overrides.llm.error = RuntimeError("connection refused")
    assert client.get("/ask", params={"query": "How do I restart the billing pods?"}).status_code == 502
    llm_probe["probe"] = ProbeResult(False, "Ollama server unreachable (URLError)")
    n = nodes(topology(client))
    assert n["llm"]["status"] == "down" and "unreachable" in n["llm"]["summary"]
    assert n["llm"]["errors"][0]["message"] == "llm_provider_error in rag_pipeline.generate_answer (RuntimeError)"
    assert n["answer"]["status"] != "down"  # the failure is the LLM's, not answer generation's
    # The server comes back: the probe passes but the last use failed -> degraded, not ok.
    llm_probe["probe"] = ProbeResult(True, "Ollama reachable, llama3.2 available")
    assert nodes(topology(client))["llm"]["status"] == "degraded"


def test_unexpected_failure_is_recorded_and_attributed_to_its_component(client, llm_probe, monkeypatch, settings):
    upload(client, ("runbook.md", DOC.encode(), "text/markdown"))
    monkeypatch.setattr(hybrid.Bm25Index, "search", lambda self, *a, **k: hybrid.tokenize(None))  # raises in hybrid
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, retrieval_strategy="keyword")
    with TestClient(main.app, headers=client.headers, cookies=client.cookies, raise_server_exceptions=False) as c:
        assert c.get("/ask", params={"query": "restart billing pods"}).status_code == 500
        n = nodes(topology(c))
    assert n["bm25"]["status"] == "down", n["bm25"]
    assert n["bm25"]["errors"][0]["message"].startswith("internal_error in hybrid.")
    assert n["dense"]["status"] == "inactive"  # RETRIEVAL_STRATEGY=keyword turns dense search off: not a failure


def test_failure_attribution_rules():
    assert failed_component("vector_index_error", None) == "chroma"
    assert failed_component("internal_error", {"module": "hybrid", "function": "rrf_fuse"}) == "rrf"
    assert failed_component("internal_error", {"module": "graph", "function": "graph_search"}) == "graph"
    assert failed_component("internal_error", {"module": "rag_pipeline", "function": "generate_answer"}) == "answer"
    assert failed_component("internal_error", {"library": "sqlalchemy", "type": "OperationalError"}) == "database"
    assert failed_component("internal_error", {"module": "main", "function": "ask"}) == "api"


def test_ingestion_failures_mark_extraction_with_the_document_named(client, llm_probe):
    bad = b"%PDF-1.4 not really a pdf"
    upload(client, ("broken.pdf", bad, "application/pdf"))
    n = nodes(topology(client))
    assert n["extraction"]["status"] == "down"
    assert "broken.pdf" in n["extraction"]["errors"][0]["message"]
    upload(client, ("ok.pdf", make_pdf(["Fine page."]), "application/pdf"))
    assert nodes(topology(client))["extraction"]["status"] == "degraded"  # recovered, failure within the hour


def test_worker_mode_requires_a_live_heartbeat(client, llm_probe, settings, session_factory, index, embedder):
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, ingestion_mode="worker")
    n = nodes(topology(client))
    assert n["worker"]["status"] == "down" and "No worker has reported" in n["worker"]["summary"]
    worker = Worker(settings=settings, session_factory=session_factory, index_factory=lambda: index,
                    embedder_factory=lambda: embedder, worker_id="test-worker")
    worker.beat(force=True)
    body = topology(client)
    assert nodes(body)["worker"]["status"] == "ok"
    assert edges(body)["i:api-worker"]["enabled"] and not edges(body)["i:api-extraction"]["enabled"]
    worker.beat(stopped=True)
    assert nodes(topology(client))["worker"]["status"] == "down"


def test_topology_is_tenant_scoped_and_needs_analytics_permission(client, login_as, llm_probe):
    upload(client, ("broken.pdf", b"%PDF-1.4 junk", "application/pdf"))
    other = login_as("ops@other.example", role="tenant_admin", tenant="other")
    n = nodes(topology(other))
    assert n["extraction"]["status"] == "idle" and n["extraction"]["errors"] == []
    member = login_as("reader@example.com")
    assert member.get("/system/topology").status_code == 403
