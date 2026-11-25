"""Phase 3: tenant-configurable knowledge domains, document types, metadata and classification."""
from __future__ import annotations

import pytest
from conftest import upload
from sqlalchemy import select

from smartdocs_ai.db import ensure_tenant
from smartdocs_ai.db.models import Chunk, KnowledgeDomain
from smartdocs_ai.taxonomy import DOMAIN_TEMPLATES, TaxonomyService

AUTH_DOC = "Authentication architecture: the identity provider issues tokens to every service. " * 5
RUNBOOK = "Deployment runbook: roll out the service, watch the dashboards, roll back on errors. " * 5


def domains(client) -> list[dict]:
    return client.get("/taxonomy/domains").json()["domains"]


def by_key(client, key: str) -> dict:
    return next(d for d in domains(client) if d["key"] == key)


def new_doc(client, name="auth.txt", text=AUTH_DOC) -> str:
    return upload(client, (name, text.encode(), "text/plain")).json()["documents"][0]["document_id"]


def classify(client, doc_id, **body):
    return client.patch(f"/documents/{doc_id}/classification", json=body)


# --------------------------------------------------------------------------- seeding and templates


def test_default_domains_are_seeded_once_as_editable_templates(client, session):
    all_domains = domains(client)
    top = [d for d in all_domains if d["parent_id"] is None]
    assert [d["name"] for d in top] == ["Architectural", "Operational", "Security & Compliance", "Business"]
    assert not {"Technical", "Compliance"} & {d["name"] for d in top}  # no extra mandatory top-level domains
    assert len(all_domains) == len(DOMAIN_TEMPLATES) + sum(len(t.children) for t in DOMAIN_TEMPLATES)
    assert all(d["template_key"] for d in all_domains)
    sec = next(d for d in top if d["key"] == "security_and_compliance")
    assert {"security", "compliance"} <= set(sec["aliases"])
    iam = by_key(client, "security_and_compliance.identity_and_access_management")
    assert iam["depth"] == 2 and iam["path"] == ["Security & Compliance", "Identity and access management"]
    templates = client.get("/taxonomy/templates").json()["templates"]
    assert {t["status"] for t in templates} == {"applied"}
    types = client.get("/taxonomy/document-types").json()["document_types"]
    assert {"Policy", "Runbook", "Design document"} <= {t["name"] for t in types}

    # A deleted seeded domain is not re-created when the tenant is initialised again.
    dep = by_key(client, "architectural.dependencies")
    assert client.delete(f"/taxonomy/domains/{dep['id']}").status_code == 204
    ensure_tenant(session, "default")
    assert "architectural.dependencies" not in {d["key"] for d in domains(client)}
    assert next(t for t in client.get("/taxonomy/templates").json()["templates"]
                if t["key"] == "architectural")["status"] == "partial"


def test_templates_can_be_reapplied_and_skip_name_clashes(client):
    for d in [d for d in domains(client) if d["key"].startswith("business.")]:
        assert client.delete(f"/taxonomy/domains/{d['id']}").status_code == 204
    business = by_key(client, "business")
    # A custom subdomain that clashes with a template subdomain's name is left alone.
    client.post("/taxonomy/domains", json={"name": "Business processes", "parent_id": business["id"], "key": "my_bp"})
    result = client.post("/taxonomy/templates/apply", json={"template_keys": ["business"]}).json()
    assert len(result["created"]) == 3
    assert result["skipped"] == [{"template_key": "business.business_processes", "reason": "name_exists"}]
    assert client.post("/taxonomy/templates/apply", json={"template_keys": ["business"]}).json()["created"] == []
    assert client.post("/taxonomy/templates/apply", json={"template_keys": ["nope"]}).status_code == 400


def test_seeding_is_configurable_per_tenant(session):
    ensure_tenant(session, "globex", seed_templates=("operational",), seed_document_types=False)
    globex = TaxonomyService(session, "globex")
    assert {d.key for d in globex.domains() if d.parent_id is None} == {"operational"}
    assert globex.document_types() == []
    ensure_tenant(session, "initech", seed_templates=())
    assert TaxonomyService(session, "initech").domains() == []


def test_taxonomies_are_tenant_specific(client, session):
    ensure_tenant(session, "globex", seed_templates=())
    other = TaxonomyService(session, "globex").create_domain(name="Treasury")
    assert "Treasury" not in {d["name"] for d in domains(client)}
    assert client.get(f"/taxonomy/domains/{other.id}").status_code == 404
    r = client.post("/taxonomy/domains", json={"name": "Sub", "parent_id": other.id})
    assert (r.status_code, r.json()["code"]) == (400, "invalid_parent")
    doc = new_doc(client)
    r = classify(client, doc, domains=[{"domain_id": other.id}])
    assert (r.status_code, r.json()["code"]) == (400, "invalid_domain")
    # The same name is fine in another tenant.
    assert client.post("/taxonomy/domains", json={"name": "Treasury"}).status_code == 201


# --------------------------------------------------------------------------- domain management


def test_add_rename_alias_and_disable_domains(client):
    r = client.post("/taxonomy/domains", json={
        "name": "Data Platform", "description": "Warehouses and pipelines", "aliases": ["data", "DATA", "lakehouse"],
        "external_id": "CAT-42",
    })
    assert r.status_code == 201
    d = r.json()
    assert (d["key"], d["aliases"], d["depth"], d["effective_enabled"]) == ("data_platform", ["data", "lakehouse"], 1, True)
    renamed = client.patch(f"/taxonomy/domains/{d['id']}", json={"name": "Data & Analytics", "aliases": ["bi"]}).json()
    assert (renamed["name"], renamed["key"], renamed["aliases"]) == ("Data & Analytics", "data_platform", ["bi"])
    disabled = client.patch(f"/taxonomy/domains/{d['id']}", json={"enabled": False}).json()
    assert disabled["enabled"] is False
    assert d["id"] not in {x["id"] for x in client.get("/taxonomy/domains", params={"include_disabled": False}).json()["domains"]}


def test_duplicate_names_keys_aliases_and_external_ids_are_rejected(client):
    arch = by_key(client, "architectural")
    ops = by_key(client, "operational")
    cases = [
        ({"name": "architectural"}, "duplicate_name"),  # same sibling name, case-insensitive
        ({"name": "X", "key": "operational"}, "duplicate_key"),
        ({"name": "X", "aliases": ["security"]}, "duplicate_alias"),  # alias of Security & Compliance
        ({"name": "Architecture"}, "duplicate_alias"),  # a name equal to another domain's alias
    ]
    for body, code in cases:
        r = client.post("/taxonomy/domains", json=body)
        assert (r.status_code, r.json()["code"]) == (409, code), body
    client.post("/taxonomy/domains", json={"name": "Y", "external_id": "EXT-1"})
    r = client.post("/taxonomy/domains", json={"name": "Z", "external_id": "EXT-1"})
    assert (r.status_code, r.json()["code"]) == (409, "duplicate_external_id")
    # The same name under different parents is allowed.
    assert client.post("/taxonomy/domains", json={"name": "Tooling", "parent_id": arch["id"]}).status_code == 201
    assert client.post("/taxonomy/domains", json={"name": "Tooling", "parent_id": ops["id"]}).status_code == 201
    r = client.post("/taxonomy/domains", json={"name": "Bad", "key": "Not A Key!"})
    assert (r.status_code, r.json()["code"]) == (400, "invalid_key")


def test_nested_hierarchy_validation(client):
    root = client.post("/taxonomy/domains", json={"name": "Root"}).json()
    child = client.post("/taxonomy/domains", json={"name": "Child", "parent_id": root["id"]}).json()
    grandchild = client.post("/taxonomy/domains", json={"name": "Grandchild", "parent_id": child["id"]}).json()
    assert grandchild["depth"] == 3 and grandchild["path"] == ["Root", "Child", "Grandchild"]

    r = client.patch(f"/taxonomy/domains/{root['id']}", json={"parent_id": grandchild["id"]})
    assert (r.status_code, r.json()["code"]) == (400, "circular_hierarchy")
    r = client.patch(f"/taxonomy/domains/{root['id']}", json={"parent_id": root["id"]})
    assert (r.status_code, r.json()["code"]) == (400, "circular_hierarchy")
    r = client.patch(f"/taxonomy/domains/{root['id']}", json={"parent_id": "doesnotexist"})
    assert (r.status_code, r.json()["code"]) == (400, "invalid_parent")

    level = grandchild
    for n in (4, 5):
        level = client.post("/taxonomy/domains", json={"name": f"L{n}", "parent_id": level["id"]}).json()
    r = client.post("/taxonomy/domains", json={"name": "L6", "parent_id": level["id"]})
    assert (r.status_code, r.json()["code"]) == (400, "max_depth_exceeded")
    # Moving a subtree is checked against its height: Root's subtree is 5 levels deep.
    other = client.post("/taxonomy/domains", json={"name": "Other"}).json()
    r = client.patch(f"/taxonomy/domains/{root['id']}", json={"parent_id": other["id"]})
    assert (r.status_code, r.json()["code"]) == (400, "max_depth_exceeded")
    assert client.patch(f"/taxonomy/domains/{child['id']}", json={"parent_id": other["id"]}).status_code == 200

    # Reorganise: promote Grandchild (with its subtree) to the top level.
    moved = client.patch(f"/taxonomy/domains/{grandchild['id']}", json={"parent_id": None}).json()
    assert (moved["depth"], moved["path"]) == (1, ["Grandchild"])
    assert next(d for d in domains(client) if d["name"] == "L4")["path"] == ["Grandchild", "L4"]
    r = client.patch(f"/taxonomy/domains/{other['id']}", json={"name": "Grandchild"})
    assert (r.status_code, r.json()["code"]) == (409, "duplicate_name")


def test_move_and_reorder_domains(client):
    ops = by_key(client, "operational")
    runbooks = by_key(client, "operational.sops_and_runbooks")
    arch = by_key(client, "architectural")
    moved = client.patch(f"/taxonomy/domains/{runbooks['id']}", json={"parent_id": arch["id"]}).json()
    assert moved["path"] == ["Architectural", "SOPs and runbooks"]
    assert by_key(client, "operational")["subdomain_count"] == ops["subdomain_count"] - 1
    top = [d["id"] for d in domains(client) if d["parent_id"] is None]
    new_order = list(reversed(top))
    listing = client.post("/taxonomy/domains/reorder", json={"parent_id": None, "ordered_ids": new_order}).json()
    assert [d["id"] for d in listing["domains"] if d["parent_id"] is None] == new_order
    r = client.post("/taxonomy/domains/reorder", json={"parent_id": None, "ordered_ids": new_order[:2]})
    assert (r.status_code, r.json()["code"]) == (400, "invalid_order")


def test_referenced_domains_cannot_be_deleted(client):
    arch = by_key(client, "architectural")
    r = client.delete(f"/taxonomy/domains/{arch['id']}")
    assert (r.status_code, r.json()["code"], r.json()["subdomains"]) == (409, "domain_has_children", 5)
    leaf = by_key(client, "architectural.dependencies")
    doc = new_doc(client)
    classify(client, doc, domains=[{"domain_id": leaf["id"]}])
    r = client.delete(f"/taxonomy/domains/{leaf['id']}")
    assert (r.status_code, r.json()["code"], r.json()["documents"]) == (409, "domain_in_use", 1)
    # Deleting the document releases the reference; then the domain can be removed.
    assert client.delete(f"/documents/{doc}").status_code == 200
    assert client.delete(f"/taxonomy/domains/{leaf['id']}").status_code == 204


def test_only_admins_manage_the_taxonomy_and_members_cannot_classify(client, login_as):
    arch = by_key(client, "architectural")
    member = login_as("mia@example.com", "member", all_domains=True)
    manager = login_as("kim@example.com", "knowledge_manager", all_domains=True)
    info = member.get("/system/info").json()
    assert info["viewer"]["role"] == "member" and "manage_taxonomy" not in info["viewer"]["permissions"]
    writes = [
        ("post", "/taxonomy/domains", {"name": "Nope"}),
        ("patch", f"/taxonomy/domains/{arch['id']}", {"name": "Nope"}),
        ("delete", f"/taxonomy/domains/{arch['id']}", None),
        ("post", "/taxonomy/templates/apply", {"template_keys": ["business"]}),
        ("post", "/taxonomy/document-types", {"name": "Nope"}),
        ("post", "/taxonomy/metadata-fields", {"label": "Nope", "field_type": "string"}),
    ]
    for method, url, body in writes:
        r = member.request(method.upper(), url, json=body)
        assert (r.status_code, r.json()["code"]) == (403, "forbidden"), url
    assert member.get("/taxonomy/domains").status_code == 200  # reading is allowed
    doc = new_doc(client)
    r = classify(member, doc, domains=[{"domain_id": arch["id"]}])
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")  # members have no admin functions

    # Knowledge managers classify and edit domain content, but not the taxonomy's structure.
    r = classify(manager, doc, domains=[{"domain_id": arch["id"], "role": "primary"}])
    assert r.status_code == 200
    assert r.json()["classification"]["domains"][0]["assigned_by"] == "kim@example.com"
    assert manager.patch(f"/taxonomy/domains/{arch['id']}", json={"description": "Systems"}).status_code == 200
    r = manager.patch(f"/taxonomy/domains/{arch['id']}", json={"enabled": False})
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    r = manager.post("/taxonomy/domains", json={"name": "Top level"})
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    assert manager.post("/taxonomy/domains", json={"name": "Caching", "parent_id": arch["id"]}).status_code == 201
    for method, url, body in writes[2:]:
        assert manager.request(method.upper(), url, json=body).status_code == 403, url


# --------------------------------------------------------------------------- classification


def test_document_can_belong_to_several_domains(client):
    arch = by_key(client, "architectural")
    sec = by_key(client, "security_and_compliance")
    iam = by_key(client, "security_and_compliance.identity_and_access_management")
    doc = new_doc(client)
    assert client.get(f"/documents/{doc}/classification").json()["status"] == "unclassified"
    r = classify(client, doc, domains=[
        {"domain_id": arch["id"], "role": "primary"}, {"domain_id": sec["id"]}, {"domain_id": iam["id"]},
    ])
    c = r.json()["classification"]
    assert c["status"] == "classified"
    assert [(d["key"], d["role"]) for d in c["domains"]] == [
        ("architectural", "primary"), ("security_and_compliance", "secondary"),
        ("security_and_compliance.identity_and_access_management", "secondary"),
    ]
    assert all(d["source"] == "manual" and d["assigned_by"] == "tester@example.com" for d in c["domains"])
    listed = client.get("/documents").json()["documents"][0]
    assert listed["classification_status"] == "classified"
    assert [d["role"] for d in listed["domains"]] == ["primary", "secondary", "secondary"]

    # Cross-domain documents are found under each domain (and under a parent via its subdomain).
    runbook = new_doc(client, "runbook.txt", RUNBOOK)
    ops = by_key(client, "operational")
    classify(client, runbook, domains=[{"domain_id": ops["id"], "role": "primary"}, {"domain_id": arch["id"]}])
    ids = lambda **p: {d["id"] for d in client.get("/documents", params=p).json()["documents"]}  # noqa: E731
    assert ids(domain_id=arch["id"]) == {doc, runbook}
    assert ids(domain_id=ops["id"]) == {runbook}
    assert ids(domain_id=sec["id"]) == {doc}
    assert ids(domain_id=sec["id"], include_subdomains=False) == {doc}
    only_iam = new_doc(client, "iam.txt", "Access reviews happen quarterly for privileged accounts. " * 5)
    classify(client, only_iam, domains=[{"domain_id": iam["id"]}])
    assert only_iam in ids(domain_id=sec["id"]) and only_iam not in ids(domain_id=sec["id"], include_subdomains=False)


def test_primary_domain_is_optional_but_unique(client):
    arch, ops = by_key(client, "architectural"), by_key(client, "operational")
    doc = new_doc(client)
    r = classify(client, doc, domains=[{"domain_id": arch["id"], "role": "primary"}, {"domain_id": ops["id"], "role": "primary"}])
    assert (r.status_code, r.json()["code"]) == (400, "multiple_primary_domains")
    r = classify(client, doc, domains=[{"domain_id": arch["id"]}, {"domain_id": ops["id"]}])
    assert r.status_code == 200 and {d["role"] for d in r.json()["classification"]["domains"]} == {"secondary"}
    r = classify(client, doc, domains=[{"domain_id": arch["id"]}, {"domain_id": arch["id"]}])
    assert (r.status_code, r.json()["code"]) == (400, "duplicate_domain")


def test_provenance_is_preserved_and_corrections_are_audited(client):
    arch, sec = by_key(client, "architectural"), by_key(client, "security_and_compliance")
    doc = new_doc(client)
    classify(client, doc, domains=[{"domain_id": arch["id"], "confidence": 0.7}], source="import")
    first = client.get(f"/documents/{doc}/classification").json()["domains"][0]
    assert (first["source"], first["confidence"]) == ("import", 0.7)

    # Adding a domain keeps the unchanged assignment's provenance; the new one is manual.
    classify(client, doc, domains=[{"domain_id": arch["id"]}, {"domain_id": sec["id"], "role": "primary"}])
    c = {d["key"]: d for d in client.get(f"/documents/{doc}/classification").json()["domains"]}
    assert (c["architectural"]["source"], c["architectural"]["assigned_at"]) == ("import", first["assigned_at"])
    assert c["security_and_compliance"]["source"] == "manual"

    # A manual correction (role change) re-attributes that assignment.
    classify(client, doc, domains=[{"domain_id": arch["id"], "role": "primary"}, {"domain_id": sec["id"]}])
    c = {d["key"]: d for d in client.get(f"/documents/{doc}/classification").json()["domains"]}
    assert (c["architectural"]["role"], c["architectural"]["source"]) == ("primary", "manual")

    events = client.get(f"/documents/{doc}/classification/history").json()["events"]
    assert len(events) == 3 and events[0]["action"] == "document.classification_updated"
    assert events[-1]["details"]["source"] == "import"
    assert events[0]["details"]["before"]["domains"] != events[0]["details"]["after"]["domains"]


def test_unclassified_and_needs_classification_states(client):
    arch = by_key(client, "architectural")
    doc = new_doc(client)
    ids = lambda s: {d["id"] for d in client.get("/documents", params={"classification": s}).json()["documents"]}  # noqa: E731
    assert doc in ids("unclassified")
    assert classify(client, doc, needs_classification=True).json()["classification"]["status"] == "needs_classification"
    assert doc in ids("needs_classification")
    # Assigning domains clears the flag; flagging again keeps the domains.
    assert classify(client, doc, domains=[{"domain_id": arch["id"]}]).json()["classification"]["status"] == "classified"
    flagged = classify(client, doc, needs_classification=True).json()["classification"]
    assert flagged["status"] == "needs_classification" and len(flagged["domains"]) == 1
    assert classify(client, doc, needs_classification=False).json()["classification"]["status"] == "classified"
    assert classify(client, doc, domains=[]).json()["classification"]["status"] == "unclassified"


def test_disabled_domains_cannot_be_newly_assigned_but_existing_assignments_survive(client):
    arch = by_key(client, "architectural")
    deps = by_key(client, "architectural.dependencies")
    doc = new_doc(client)
    classify(client, doc, domains=[{"domain_id": deps["id"]}])
    client.patch(f"/taxonomy/domains/{arch['id']}", json={"enabled": False})  # disables the subtree
    assert by_key(client, "architectural.dependencies")["effective_enabled"] is False
    other = new_doc(client, "other.txt", RUNBOOK)
    r = classify(client, other, domains=[{"domain_id": deps["id"]}])
    assert (r.status_code, r.json()["code"]) == (400, "domain_disabled")
    c = client.get(f"/documents/{doc}/classification").json()
    assert [d["key"] for d in c["domains"]] == ["architectural.dependencies"] and c["domains"][0]["enabled"] is False
    # Re-saving the document with its existing (disabled) domain is allowed.
    assert classify(client, doc, domains=[{"domain_id": deps["id"]}]).status_code == 200


def test_document_type_and_external_id(client):
    types = {t["key"]: t for t in client.get("/taxonomy/document-types").json()["document_types"]}
    doc = new_doc(client)
    c = classify(client, doc, document_type_id=types["runbook"]["id"], external_id="DOC-001").json()["classification"]
    assert (c["document_type"]["name"], c["external_id"]) == ("Runbook", "DOC-001")
    listed = client.get("/documents", params={"document_type_id": types["runbook"]["id"]}).json()["documents"]
    assert [d["id"] for d in listed] == [doc] and listed[0]["document_type"]["name"] == "Runbook"
    assert [d["id"] for d in client.get("/documents", params={"q": "doc-001"}).json()["documents"]] == [doc]
    other = new_doc(client, "other.txt", RUNBOOK)
    r = classify(client, other, external_id="DOC-001")
    assert (r.status_code, r.json()["code"]) == (409, "duplicate_external_id")
    r = classify(client, other, document_type_id="nope")
    assert (r.status_code, r.json()["code"]) == (400, "invalid_document_type")
    r = client.delete(f"/taxonomy/document-types/{types['runbook']['id']}")
    assert (r.status_code, r.json()["code"]) == (409, "document_type_in_use")
    assert classify(client, doc, document_type_id=None).json()["classification"]["document_type"] is None
    assert client.delete(f"/taxonomy/document-types/{types['runbook']['id']}").status_code == 204


def test_custom_metadata_fields_and_values(client):
    owner = client.post("/taxonomy/metadata-fields", json={"label": "Owner", "field_type": "string"}).json()
    review = client.post("/taxonomy/metadata-fields", json={"label": "Review date", "field_type": "date"}).json()
    tier = client.post("/taxonomy/metadata-fields", json={
        "label": "Criticality", "field_type": "enum", "options": ["low", "high"],
    }).json()
    assert (owner["key"], tier["options"]) == ("owner", ["low", "high"])
    r = client.post("/taxonomy/metadata-fields", json={"label": "Bad", "field_type": "enum"})
    assert (r.status_code, r.json()["code"]) == (400, "options_required")

    doc = new_doc(client)
    c = classify(client, doc, metadata={"owner": "Platform team", "review_date": "2027-01-31", "criticality": "high"})
    values = {m["key"]: m["value"] for m in c.json()["classification"]["metadata"]}
    assert values == {"owner": "Platform team", "review_date": "2027-01-31", "criticality": "high"}
    for bad, code in [({"criticality": "urgent"}, "invalid_metadata_value"),
                      ({"review_date": "next week"}, "invalid_metadata_value"),
                      ({"nope": 1}, "unknown_metadata_field")]:
        r = classify(client, doc, metadata=bad)
        assert (r.status_code, r.json()["code"]) == (400, code)
    # Merge semantics: only the given keys change; null clears one.
    c = classify(client, doc, metadata={"owner": None}).json()["classification"]
    assert {m["key"] for m in c["metadata"]} == {"review_date", "criticality"}

    r = client.patch(f"/taxonomy/metadata-fields/{tier['id']}", json={"options": ["low"]})
    assert (r.status_code, r.json()["code"]) == (409, "option_in_use")
    r = client.patch(f"/taxonomy/metadata-fields/{review['id']}", json={"field_type": "string"})
    assert (r.status_code, r.json()["code"]) == (409, "field_in_use")
    r = client.delete(f"/taxonomy/metadata-fields/{tier['id']}")
    assert (r.status_code, r.json()["code"]) == (409, "field_in_use")
    assert client.delete(f"/taxonomy/metadata-fields/{owner['id']}").status_code == 204  # no values left


def test_classification_updates_vector_metadata_without_reprocessing(client, session, index, overrides):
    arch, sec = by_key(client, "architectural"), by_key(client, "security_and_compliance")
    doc = new_doc(client)
    chunk_ids = list(session.scalars(select(Chunk.id).where(Chunk.document_id == doc)))
    embed_calls = overrides.embedder.embeddings.calls
    jobs_before = client.get("/ingestion/jobs").json()["total"]

    r = classify(client, doc, domains=[{"domain_id": arch["id"], "role": "primary"}, {"domain_id": sec["id"]}])
    assert r.json()["index_sync"] == {"attempted": True, "synced": True, "chunks_updated": len(chunk_ids)}
    metas = index.metadata_for(chunk_ids)
    assert all(m["domain_ids"] == [arch["id"], sec["id"]] and m["primary_domain_id"] == arch["id"] for m in metas.values())
    assert all(m["classification_revision"] == 1 for m in metas.values())
    # Filtering the index by domain works on the stored references.
    assert index.ids_where({"domain_ids": {"$contains": sec["id"]}}) == set(chunk_ids)

    # Removing every domain removes the keys; renaming a domain changes nothing in the index.
    classify(client, doc, domains=[])
    assert all("domain_ids" not in m and "primary_domain_id" not in m for m in index.metadata_for(chunk_ids).values())
    client.patch(f"/taxonomy/domains/{arch['id']}", json={"name": "Architecture & Design"})
    assert overrides.embedder.embeddings.calls == embed_calls  # nothing was re-embedded
    assert client.get("/ingestion/jobs").json()["total"] == jobs_before  # nothing was re-ingested
    assert client.get(f"/documents/{doc}").json()["index_metadata_stale"] is False


def test_failed_metadata_sync_is_saved_marked_stale_and_retryable(client, index, monkeypatch):
    arch = by_key(client, "architectural")
    doc = new_doc(client)

    def broken(*a, **kw):
        raise RuntimeError("chroma unavailable")

    monkeypatch.setattr(index, "update_metadata", broken)
    r = classify(client, doc, domains=[{"domain_id": arch["id"]}])
    assert r.status_code == 200 and r.json()["index_sync"]["synced"] is False
    assert r.json()["classification"]["domains"][0]["key"] == "architectural"  # SQL change kept
    assert client.get(f"/documents/{doc}").json()["index_metadata_stale"] is True
    assert client.get("/index/stats").json()["documents_metadata_stale"] == 1
    r = client.post(f"/documents/{doc}/classification/sync")
    assert (r.status_code, r.json()["code"]) == (502, "vector_index_error")

    monkeypatch.undo()
    assert client.post(f"/documents/{doc}/classification/sync").json()["synced"] is True
    assert client.get("/index/stats").json()["documents_metadata_stale"] == 0


def test_reindex_and_new_versions_carry_current_classification(client, index, session):
    ops = by_key(client, "operational")
    doc = new_doc(client, "runbook.txt", RUNBOOK)
    classify(client, doc, domains=[{"domain_id": ops["id"], "role": "primary"}])
    upload(client, ("runbook.txt", (RUNBOOK + " Updated escalation contacts.").encode(), "text/plain"))
    detail = client.get(f"/documents/{doc}").json()
    assert detail["latest_version_number"] == 2 and detail["index_metadata_stale"] is False
    assert [d["key"] for d in detail["domains"]] == ["operational"]  # classification spans versions
    ids = list(session.scalars(select(Chunk.id).where(Chunk.document_version_id == detail["current_version_id"])))
    assert all(m["domain_ids"] == [ops["id"]] for m in index.metadata_for(ids).values())
    assert client.post(f"/documents/{doc}/reindex").json()["status"] == "succeeded"
    assert all(m["primary_domain_id"] == ops["id"] for m in index.metadata_for(ids).values())


def test_deleted_documents_cannot_be_classified(client):
    doc = new_doc(client)
    client.delete(f"/documents/{doc}")
    r = classify(client, doc, needs_classification=True)
    assert (r.status_code, r.json()["code"]) == (409, "document_deleted")


def test_domain_rows_are_not_shared_between_tenants(session):
    ensure_tenant(session, "globex")
    keys = lambda t: {d.key for d in session.scalars(select(KnowledgeDomain).where(KnowledgeDomain.tenant_id == t))}  # noqa: E731
    assert keys("globex") == keys("default")  # same starter templates ...
    ids = lambda t: set(session.scalars(select(KnowledgeDomain.id).where(KnowledgeDomain.tenant_id == t)))  # noqa: E731
    assert not ids("globex") & ids("default")  # ... but separate, independently editable rows
