"""Phase 1: the uploader's primary knowledge scope.

An upload may name one top-level domain and optionally one of its subdomains. New documents are
classified with it (provenance ``source=upload``); nothing else is ever overwritten, and the
classification never decides who can read the document.
"""
from __future__ import annotations

from conftest import ADMIN_EMAIL, upload
from sqlalchemy import select

from smartdocs_ai.db.models import AuditEvent, IndexRecord, IndexStatus

TEXT = "Access reviews for privileged accounts happen every quarter under the security standard. " * 4


def domains(client):
    return {d["key"]: d for d in client.get("/taxonomy/domains").json()["domains"]}


def scoped_upload(c, name, text=TEXT, primary=None, sub=None):
    data = {k: v for k, v in (("primary_domain_id", primary), ("subdomain_id", sub)) if v is not None}
    return c.post("/add_docs", files=[("files", (name, text.encode(), "text/plain"))], data=data)


def classification(c, doc):
    return c.get(f"/documents/{doc}/classification").json()


def visible(c):
    return {d["id"] for d in c.get("/documents", params={"limit": 200}).json()["documents"]}


def membership_id(client, email):
    return next(m["membership_id"] for m in client.get("/admin/members").json()["members"] if m["email"] == email)


# --------------------------------------------------------------------------- 1-3: uploading with a scope


def test_upload_with_primary_domain(client, session, index):
    sec = domains(client)["security_and_compliance"]
    r = scoped_upload(client, "policy.txt", primary=sec["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    item = body["documents"][0]
    assert (item["status"], item["outcome"], item["classification"]) == ("succeeded", "created", "applied")
    assert body["scope_domain_id"] == sec["id"]

    c = classification(client, item["document_id"])
    assert c["status"] == "classified"
    [d] = c["domains"]
    assert (d["domain_id"], d["role"], d["source"], d["assigned_by"]) == (sec["id"], "primary", "upload", ADMIN_EMAIL)
    assert d["path"] == ["Security & Compliance"] and d["assigned_at"]
    assert c["index_metadata_stale"] is False  # vectors were written with the classification already in place

    ids = list(session.scalars(select(IndexRecord.chunk_id).where(
        IndexRecord.document_id == item["document_id"], IndexRecord.status == IndexStatus.INDEXED)))
    assert ids and all(m["primary_domain_id"] == sec["id"] for m in index.metadata_for(ids).values())

    [event] = client.get(f"/documents/{item['document_id']}/classification/history").json()["events"]
    assert event["details"]["source"] == "upload" and event["actor"] == ADMIN_EMAIL


def test_upload_with_primary_domain_and_subdomain(client):
    ds = domains(client)
    sec, iam = ds["security_and_compliance"], ds["security_and_compliance.identity_and_access_management"]
    item = scoped_upload(client, "iam.txt", primary=sec["id"], sub=iam["id"]).json()["documents"][0]
    [d] = classification(client, item["document_id"])["domains"]
    # One primary assignment, on the most specific choice; the parent is implied by the taxonomy.
    assert (d["domain_id"], d["role"], d["path"]) == (iam["id"], "primary", ["Security & Compliance", "Identity and access management"])
    in_parent = client.get("/documents", params={"domain_id": sec["id"]}).json()["documents"]
    assert [x["id"] for x in in_parent] == [item["document_id"]]  # found under the parent domain too


def test_upload_without_classification(client):
    for data in ({}, {"primary_domain_id": "", "subdomain_id": ""}):  # omitted, or the empty choice
        r = client.post("/add_docs", files=[("files", (f"loose-{len(data)}.txt", TEXT.encode() + str(data).encode(), "text/plain"))],
                        data=data)
        assert r.status_code == 200, r.text
        item = r.json()["documents"][0]
        assert item["classification"] is None and r.json()["scope_domain_id"] is None
        c = classification(client, item["document_id"])
        assert (c["status"], c["domains"]) == ("unclassified", [])


# --------------------------------------------------------------------------- 4-5: validation


def test_invalid_and_cross_tenant_domains_are_rejected_before_anything_is_stored(client, login_as):
    ds = domains(client)
    other_admin = login_as("eve@globex.example", "tenant_admin", tenant="globex")
    foreign = domains(other_admin)["security_and_compliance"]["id"]  # same key, another tenant's row
    jobs_before = client.get("/ingestion/jobs").json()["total"]

    cases = [
        ({"primary": "does-not-exist"}, "invalid_domain"),
        ({"primary": foreign}, "invalid_domain"),  # indistinguishable from an unknown ID
        ({"primary": ds["security_and_compliance.identity_and_access_management"]["id"]}, "primary_not_top_level"),
    ]
    client.patch(f"/taxonomy/domains/{ds['business']['id']}", json={"enabled": False})
    cases.append(({"primary": ds["business"]["id"]}, "domain_disabled"))
    for kwargs, code in cases:
        r = scoped_upload(client, "rejected.txt", **kwargs)
        assert (r.status_code, r.json()["code"]) == (400, code), (kwargs, r.text)
    assert client.get("/documents").json()["total"] == 0  # nothing was stored
    assert client.get("/ingestion/jobs").json()["total"] == jobs_before  # not even a job


def test_invalid_subdomain_parent_combinations(client):
    ds = domains(client)
    sec, arch = ds["security_and_compliance"]["id"], ds["architectural"]["id"]
    iam = ds["security_and_compliance.identity_and_access_management"]["id"]
    cases = [
        ({"primary": arch, "sub": iam}, "invalid_subdomain"),  # IAM belongs to Security, not Architecture
        ({"primary": sec, "sub": sec}, "invalid_subdomain"),
        ({"primary": sec, "sub": "does-not-exist"}, "invalid_domain"),
        ({"sub": iam}, "subdomain_without_primary"),
    ]
    for kwargs, code in cases:
        r = scoped_upload(client, "rejected.txt", **kwargs)
        assert (r.status_code, r.json()["code"]) == (400, code), (kwargs, r.text)
    assert client.get("/documents").json()["total"] == 0


# --------------------------------------------------------------------------- 6-7: taxonomy permissions


def test_knowledge_managers_edit_taxonomy_tenant_wide_and_it_is_audited(client, login_as, session):
    manager = login_as("kim@example.com", "knowledge_manager")
    ds = domains(client)
    ops = ds["operational"]["id"]
    assert manager.patch(f"/taxonomy/domains/{ops}", json={
        "name": "Operations", "description": "Running the platform", "aliases": ["ops", "sre"]}).status_code == 200
    r = manager.post("/taxonomy/domains", json={"name": "On-call", "parent_id": ops})
    assert r.status_code == 201
    actions = {(e.action, e.entity_id) for e in session.scalars(
        select(AuditEvent).where(AuditEvent.actor == "kim@example.com"))}
    assert ("taxonomy.domain_updated", ops) in actions and ("taxonomy.domain_created", r.json()["id"]) in actions
    # Taxonomy rights are not access rights: the manager still reads none of the admin's documents.
    doc = scoped_upload(client, "ops.txt", primary=ops).json()["documents"][0]["document_id"]
    assert doc not in visible(manager)
    assert manager.patch(f"/admin/members/{membership_id(client, 'kim@example.com')}",
                         json={"all_domains": True}).status_code == 403  # nor can they grant themselves access


def test_members_cannot_edit_the_taxonomy_but_scope_their_own_uploads(client, login_as):
    member = login_as("mia@example.com")
    ops = domains(client)["operational"]["id"]
    for method, url, body in (("POST", "/taxonomy/domains", {"name": "Nope", "parent_id": ops}),
                              ("PATCH", f"/taxonomy/domains/{ops}", {"aliases": ["nope"]})):
        r = member.request(method, url, json=body)
        assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    item = scoped_upload(member, "mine.txt", primary=ops).json()["documents"][0]
    assert item["classification"] == "applied"
    assert classification(member, item["document_id"])["domains"][0]["assigned_by"] == "mia@example.com"


# --------------------------------------------------------------------------- 8-10: authorization


def test_classification_does_not_grant_access(client, login_as):
    sec = domains(client)["security_and_compliance"]["id"]
    doc = scoped_upload(client, "secret-policy.txt", primary=sec).json()["documents"][0]["document_id"]
    member = login_as("ned@example.com")
    assert doc not in visible(member)
    assert member.get(f"/documents/{doc}").status_code == 404
    assert member.get("/documents", params={"domain_id": sec}).json()["total"] == 0
    answer = member.get("/ask", params={"query": "privileged accounts access reviews", "domain_id": sec}).json()
    assert answer["source_documents"] == []


def test_all_domains_is_an_explicit_grant_and_deny_wins(client, login_as):
    sec = domains(client)["security_and_compliance"]["id"]
    doc = scoped_upload(client, "policy.txt", primary=sec).json()["documents"][0]["document_id"]
    reader = login_as("ola@example.com")
    assert doc not in visible(reader)
    r = client.patch(f"/admin/members/{membership_id(client, 'ola@example.com')}", json={"all_domains": True})
    assert r.status_code == 200 and r.json()["all_domains"] is True  # granted by a tenant admin
    assert doc in visible(reader)

    r = client.put(f"/documents/{doc}/access", json={"entries": [
        {"membership_id": membership_id(client, "ola@example.com"), "effect": "deny"}]})
    assert r.status_code == 200
    assert doc not in visible(reader) and reader.get(f"/documents/{doc}").status_code == 404
    answer = reader.get("/ask", params={"query": "privileged accounts access reviews"}).json()
    assert doc not in {s["metadata"]["document_id"] for s in answer["source_documents"]}


# --------------------------------------------------------------------------- 11: existing data


def test_existing_documents_and_classifications_keep_working(client):
    ds = domains(client)
    arch, sec = ds["architectural"]["id"], ds["security_and_compliance"]["id"]
    # A pre-existing document classified the old way: one secondary domain, no primary.
    legacy = upload(client, ("legacy.txt", TEXT.encode(), "text/plain")).json()["documents"][0]["document_id"]
    r = client.patch(f"/documents/{legacy}/classification", json={"domains": [{"domain_id": arch}]})
    assert r.status_code == 200
    before = classification(client, legacy)["domains"]
    assert [(d["role"], d["source"]) for d in before] == [("secondary", "manual")]

    # A new version uploaded with a different scope does not overwrite the existing classification.
    r = scoped_upload(client, "legacy.txt", text=TEXT + " Revised.", primary=sec).json()
    assert (r["documents"][0]["outcome"], r["documents"][0]["classification"]) == ("new_version", "kept_existing")
    assert classification(client, legacy)["domains"] == before
    # Identical content is a duplicate: nothing is created or classified.
    r = scoped_upload(client, "copy.txt", text=TEXT + " Revised.", primary=sec).json()
    assert (r["documents"][0]["status"], r["documents"][0]["classification"]) == ("duplicate", "not_applied")

    # Unclassified and secondary-only documents stay listable, filterable and answerable.
    loose = upload(client, ("loose.txt", b"Loose notes on the warehouse migration timeline. " * 4, "text/plain"))
    loose_id = loose.json()["documents"][0]["document_id"]
    assert {legacy, loose_id} <= {d["id"] for d in client.get("/documents").json()["documents"]}
    assert [d["id"] for d in client.get("/documents", params={"domain_id": arch}).json()["documents"]] == [legacy]
    answer = client.get("/ask", params={"query": "warehouse migration timeline"}).json()
    assert loose_id in {s["metadata"]["document_id"] for s in answer["source_documents"]}

    # The upload provenance cannot be claimed through the classification editor.
    r = client.patch(f"/documents/{legacy}/classification", json={"domains": [], "source": "upload"})
    assert r.status_code == 422
