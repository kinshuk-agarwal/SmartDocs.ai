"""Phase 3: retrieval evaluation - dataset validation, the runner (corpus and live mode),
persistence, isolation from user uploads and authorization."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import KeywordEmbeddings, make_embedder, make_member, signed_in, upload
from sqlalchemy import func, select

from smartdocs_ai.access import DocumentAccess, Principal
from smartdocs_ai.config import PROJECT_ROOT, Settings
from smartdocs_ai.db.models import Document, DocumentVersion, EvaluationRun, IngestionJob, QueryLog
from smartdocs_ai.errors import EmbeddingProviderError
from smartdocs_ai.eval_dataset import CATEGORIES, DatasetError, discover_datasets, load_dataset
from smartdocs_ai.eval_metrics import ranking_metrics
from smartdocs_ai.evaluation import corpus_tenant_id, get_dataset, run_evaluation

RUNBOOK = """# Runbook

## Severity

A critical outage is declared as severity one. Severity one incidents are acknowledged within five minutes.

## Postmortem

Every severity one incident gets a written postmortem within five business days.
"""
POLICY = """# Retention policy

## Schedule

Audit logs are retained for one year in write once storage.

## Deletion

Customer deletion requests are completed within thirty days.
"""
PENDING = {"status": "pending"}
VERIFIED = {"status": "verified", "by": "reviewer", "on": "2026-11-27", "method": "read the source"}


def write_dataset(root: Path, name: str = "unit", *, corpus: dict[str, str] | None = None, queries=None,
                  verification=VERIFIED, purpose: str = "benchmark") -> Path:
    directory = root / name
    (directory / "corpus").mkdir(parents=True, exist_ok=True)
    entries = None
    if corpus is not None:
        entries = []
        for key, text in corpus.items():
            path = directory / "corpus" / f"{key}.md"
            path.write_text(text, encoding="utf-8")
            entries.append({"key": key, "path": f"corpus/{key}.md", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    spec = {"format": 1, "name": name, "version": "1.0", "purpose": purpose,
            "queries": [{**q, "verification": q.get("verification", verification)} for q in queries]}
    if entries is not None:
        spec["corpus"] = entries
    (directory / "dataset.json").write_text(json.dumps(spec), encoding="utf-8")
    return directory


def standard_queries():
    return [
        {"id": "q-ack", "category": "factual", "query": "how fast is a severity one incident acknowledged",
         "relevant": [{"document": "runbook", "quote": "acknowledged within five minutes", "grade": 3}]},
        {"id": "q-audit", "category": "identifier", "query": "audit logs retained write once storage",
         "relevant": [{"document": "policy", "quote": "Audit logs are retained for one year", "grade": 3}]},
        {"id": "q-both", "category": "multi_document", "query": "severity one postmortem and audit logs retained",
         "relevant": [{"document": "runbook", "quote": "written postmortem within five business days", "grade": 2},
                      {"document": "policy", "quote": "Audit logs are retained for one year", "grade": 2}]},
        {"id": "q-none", "category": "unanswerable", "query": "parental leave for warehouse staff", "relevant": []},
    ]


@pytest.fixture
def eval_root(tmp_path):
    return tmp_path / "datasets"


@pytest.fixture
def settings(settings, eval_root):
    return replace(settings, eval_datasets_dir=eval_root)


@pytest.fixture
def unit_dataset(eval_root):
    return write_dataset(eval_root, corpus={"runbook": RUNBOOK, "policy": POLICY}, queries=standard_queries())


def run_via_api(client, name="unit", **body):
    return client.post("/evaluations", json={"dataset": name, **body})


# --------------------------------------------------------------------------- dataset validation


def test_shipped_datasets_are_valid_and_cover_every_category():
    found = discover_datasets(PROJECT_ROOT / "evaluation" / "datasets")
    assert found and all(error is None for _, _, error in found), found
    seed = next(ds for name, ds, _ in found if name == "seed")
    assert seed.spec.purpose == "smoke_test" and seed.mode == "corpus"
    assert {q.category for q in seed.spec.queries} == set(CATEGORIES)
    assert 5 <= len(seed.spec.queries) <= 10


@pytest.mark.parametrize("mutate, message", [
    (lambda q: q[3]["relevant"].append({"document": "runbook", "quote": "acknowledged within", "grade": 1}), "unanswerable"),
    (lambda q: q[0].update(relevant=[]), "at least one relevant passage"),
    (lambda q: q[0]["relevant"][0].update(document="nope"), "unknown corpus document"),
    (lambda q: q[1].update(id="q-ack"), "unique"),
    (lambda q: q[0]["relevant"][0].update(grade=4), "less than or equal to 3"),
    (lambda q: q[2]["relevant"].pop(), "at least two documents"),
    (lambda q: q[0]["relevant"].append(dict(q[0]["relevant"][0])), "duplicate judgment"),
    (lambda q: q[0].update(verification={"status": "verified"}), "'by' and 'on'"),
    (lambda q: q[0].update(category="opinion"), "category"),
])
def test_invalid_datasets_are_rejected_with_a_reason(eval_root, mutate, message):
    queries = standard_queries()
    mutate(queries)
    directory = write_dataset(eval_root, corpus={"runbook": RUNBOOK, "policy": POLICY}, queries=queries)
    with pytest.raises(DatasetError, match=message):
        load_dataset(directory)


def test_corpus_files_must_match_their_hash_and_stay_inside_the_dataset(eval_root, unit_dataset):
    (unit_dataset / "corpus" / "runbook.md").write_text(RUNBOOK + "\nchanged", encoding="utf-8")
    with pytest.raises(DatasetError, match="does not match its sha256"):
        load_dataset(unit_dataset)
    spec = json.loads((unit_dataset / "dataset.json").read_text())
    spec["corpus"][0]["path"] = "../outside.md"
    (unit_dataset / "dataset.json").write_text(json.dumps(spec))
    with pytest.raises(DatasetError, match="stay inside the dataset"):
        load_dataset(unit_dataset)


def test_dataset_name_must_match_its_directory(eval_root):
    directory = write_dataset(eval_root, "unit", corpus={"runbook": RUNBOOK, "policy": POLICY}, queries=standard_queries())
    renamed = directory.rename(eval_root / "other")
    with pytest.raises(DatasetError, match="must match its directory"):
        load_dataset(renamed)


# --------------------------------------------------------------------------- corpus-mode runs


def test_unverified_labels_are_refused_unless_explicitly_allowed(client, eval_root):
    write_dataset(eval_root, corpus={"runbook": RUNBOOK, "policy": POLICY}, queries=standard_queries(),
                  verification=PENDING)
    r = run_via_api(client)
    assert r.status_code == 409 and r.json()["code"] == "labels_unverified"
    r = run_via_api(client, allow_unverified=True)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["labels_verified"] is False and run["preliminary"] is True and run["status"] == "succeeded"


def test_a_run_scores_queries_and_persists_everything(client, unit_dataset, settings, session_factory):
    r = run_via_api(client)
    assert r.status_code == 200, r.text
    run = r.json()
    assert (run["status"], run["mode"], run["preliminary"], run["labels_verified"]) == ("succeeded", "corpus", False, True)
    assert (run["query_count"], run["scored_query_count"], run["invalid_query_count"]) == (4, 3, 0)
    assert run["embedding_model"] == "test-keyword-256" and run["index_version"] == settings.index_version
    assert run["collection_name"] == settings.chroma_collection
    assert run["retrieval_config"]["strategy"] == "adaptive" and run["retrieval_config"]["depth"] == 10
    for q in run["results"]:  # every passage records how it was found
        assert all(p["retrieval"]["strategy"] in ("semantic", "keyword", "hybrid") for p in q["retrieved"])
    assert run["dataset_sha256"] == hashlib.sha256((unit_dataset / "dataset.json").read_bytes()).hexdigest()
    assert run["duration_ms"] is not None and run["finished_at"] is not None

    by_id = {q["query_id"]: q for q in run["results"]}
    ack = by_id["q-ack"]
    assert ack["status"] == "scored" and ack["first_relevant_rank"] == 1 and ack["metrics"]["mrr"] == 1.0
    assert ack["retrieved"][0]["grade"] == 3 and "acknowledged within five minutes" in ack["retrieved"][0]["text"]
    assert ack["expected"][0]["found_at_rank"] == 1 and ack["expected"][0]["matching_chunk_ids"]
    # Every stored metric is reproducible from the stored ranking.
    for q in run["results"]:
        if q["status"] == "scored":
            grades = {e["key"]: e["grade"] for e in q["expected"]}
            assert ranking_metrics([set(p["judgments"]) for p in q["retrieved"]], grades).as_dict() == pytest.approx(q["metrics"])
    none = by_id["q-none"]
    assert none["status"] == "unanswerable" and set(none["metrics"].values()) == {None}
    assert none["retrieved"] and none["top_distance"] is not None  # dense retrieval never abstains
    assert run["metrics"]["unanswerable"]["queries"] == 1 and run["metrics"]["unanswerable"]["returned_results"] == 1
    assert run["overall"]["mrr"]["n"] == 3 and set(run["metrics"]["by_category"]) == {"factual", "identifier", "multi_document"}

    # Persisted: listed, and readable again.
    listed = client.get("/evaluations").json()
    assert listed["total"] == 1 and listed["runs"][0]["id"] == run["id"]
    again = client.get(f"/evaluations/{run['id']}").json()
    assert again["results"] == run["results"] and again["metrics"] == run["metrics"]
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(QueryLog)) == 0  # not an Ask request


def test_the_corpus_is_isolated_from_the_workspace_and_loaded_once(client, unit_dataset, session_factory, settings):
    # A workspace document that matches the query words perfectly must never be retrieved.
    upload(client, ("decoy.md", b"how fast is a severity one incident acknowledged acknowledged within five minutes",
                    "text/markdown"))
    first = run_via_api(client).json()
    corpus_tenant = corpus_tenant_id(settings.tenant_id, "unit")
    with session_factory() as s:
        corpus_docs = set(s.scalars(select(Document.id).where(Document.tenant_id == corpus_tenant)))
        jobs_after_first = s.scalar(select(func.count()).select_from(IngestionJob).where(IngestionJob.tenant_id == corpus_tenant))
    assert len(corpus_docs) == 2
    for q in first["results"]:
        assert {p["document_id"] for p in q["retrieved"]} <= corpus_docs
    assert client.get("/documents").json()["total"] == 1  # the workspace only sees its own upload

    second = run_via_api(client).json()
    assert second["results"][0]["metrics"] == first["results"][0]["metrics"]
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(IngestionJob).where(IngestionJob.tenant_id == corpus_tenant)) == jobs_after_first
        assert s.scalar(select(func.count()).select_from(DocumentVersion).where(DocumentVersion.tenant_id == corpus_tenant)) == 2


def test_a_quote_missing_from_the_corpus_is_a_label_error_not_a_miss(client, eval_root):
    queries = standard_queries()
    queries[0]["relevant"][0]["quote"] = "acknowledged within ten seconds"
    write_dataset(eval_root, corpus={"runbook": RUNBOOK, "policy": POLICY}, queries=queries)
    run = run_via_api(client).json()
    bad = next(q for q in run["results"] if q["query_id"] == "q-ack")
    assert bad["status"] == "invalid_labels" and "quote not found" in bad["error"] and bad["metrics"] == {}
    assert (run["scored_query_count"], run["invalid_query_count"]) == (2, 1)
    assert run["overall"]["mrr"]["n"] == 2  # excluded from the aggregate


def test_a_failed_run_is_recorded(client, unit_dataset, overrides, session_factory):
    class QueryFails(KeywordEmbeddings):
        def embed_query(self, text):
            raise TimeoutError("provider down")

    overrides.embedder = make_embedder(QueryFails())
    r = run_via_api(client)
    assert r.status_code == 502 and r.json()["code"] == EmbeddingProviderError.code
    with session_factory() as s:
        run = s.scalars(select(EvaluationRun)).one()
        assert run.status == "failed" and run.error and run.finished_at is not None and run.results == []


def test_unknown_and_invalid_datasets(client, eval_root, unit_dataset):
    assert run_via_api(client, name="missing").status_code == 404
    (unit_dataset / "corpus" / "policy.md").write_text("changed", encoding="utf-8")
    r = run_via_api(client)
    assert r.status_code == 422 and r.json()["code"] == "dataset_invalid"
    listing = client.get("/evaluations/datasets").json()["datasets"]
    assert listing == [{**listing[0], "name": "unit", "valid": False}] and "sha256" in listing[0]["error"]


def test_dataset_listing(client, unit_dataset):
    (info,) = client.get("/evaluations/datasets").json()["datasets"]
    assert (info["name"], info["valid"], info["mode"], info["query_count"], info["labels_verified"]) == ("unit", True, "corpus", 4, True)
    assert info["categories"] == {"factual": 1, "identifier": 1, "multi_document": 1, "unanswerable": 1}


# --------------------------------------------------------------------------- live mode and authorization


def test_live_mode_respects_document_authorization(client, eval_root, settings, session_factory, index, embedder):
    upload(client, ("runbook.md", RUNBOOK.encode(), "text/markdown"))
    queries = [{"id": "q-live", "category": "factual", "query": "how fast is a severity one incident acknowledged",
                "relevant": [{"document": "runbook.md", "quote": "acknowledged within five minutes", "grade": 3}]}]
    write_dataset(eval_root, "live", queries=queries)
    as_admin = run_via_api(client, name="live").json()
    assert as_admin["mode"] == "live" and as_admin["results"][0]["first_relevant_rank"] == 1

    # A member who cannot read the admin's document: its passages are neither retrievable nor
    # usable as labels, so the label is reported unavailable instead of scored.
    member = make_member(session_factory, "reader@example.com", "member")
    with session_factory() as s:
        principal = Principal(user_id=member.user_id, email="reader@example.com", display_name="Reader",
                              tenant_id=settings.tenant_id, tenant_name="default", membership_id=member.id,
                              role="member", all_domains=False)
        access = DocumentAccess.for_principal(s, principal)
        run = run_evaluation(s, settings, index, embedder, get_dataset(settings, "live"), principal=principal,
                             access=access, owner_tenant_id=settings.tenant_id, actor=principal.actor)
        (result,) = run.results
        assert result.retrieved == [] and result.status == "invalid_labels" and "not available" in result.error


def test_members_cannot_use_evaluation(app_overrides, session_factory, unit_dataset):
    make_member(session_factory, "member@example.com", "member")
    c = signed_in("member@example.com")
    try:
        assert c.get("/evaluations").status_code == 403
        assert c.get("/evaluations/datasets").status_code == 403
        assert c.post("/evaluations", json={"dataset": "unit"}).status_code == 403
        assert c.get("/evaluations/anything").status_code == 403
    finally:
        c.close()


def test_runs_are_isolated_per_workspace(client, unit_dataset, session_factory):
    run_id = run_via_api(client).json()["id"]
    make_member(session_factory, "other-admin@example.com", "tenant_admin", tenant="other")
    c = signed_in("other-admin@example.com")
    try:
        assert c.get("/evaluations").json()["total"] == 0
        assert c.get(f"/evaluations/{run_id}").status_code == 404
    finally:
        c.close()


def test_anonymous_requests_are_rejected(anon, unit_dataset):
    assert anon.get("/evaluations").status_code == 401


# --------------------------------------------------------------------------- the shipped seed dataset


def test_seed_labels_resolve_with_the_default_chunking(client, settings, monkeypatch):
    """Every seed quote must lie within one chunk under the default chunking configuration; a label
    that cannot be resolved would silently drop out of the smoke test."""
    for name in ("CHUNKING_MODE", "CHILD_CHUNK_TOKENS", "PARENT_CHUNK_TOKENS", "CHILD_CHUNK_OVERLAP_TOKENS",
                 "PARENT_CHUNK_OVERLAP_TOKENS", "CHILD_MIN_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    defaults = Settings.from_env()
    chunking = {f: getattr(defaults, f) for f in ("chunking_mode", "child_chunk_tokens", "parent_chunk_tokens",
                                                  "child_chunk_overlap_tokens", "parent_chunk_overlap_tokens",
                                                  "child_min_tokens")}
    seeded = replace(settings, eval_datasets_dir=PROJECT_ROOT / "evaluation" / "datasets", **chunking)
    from smartdocs_ai import main
    from smartdocs_ai.config import get_settings
    main.app.dependency_overrides[get_settings] = lambda: seeded
    run = run_via_api(client, name="seed", allow_unverified=True).json()
    assert run["status"] == "succeeded" and run["preliminary"] is True
    assert run["invalid_query_count"] == 0, [q["error"] for q in run["results"] if q["error"]]
    assert run["scored_query_count"] == 6
