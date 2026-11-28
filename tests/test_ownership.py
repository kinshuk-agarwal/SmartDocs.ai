"""Ownership-based access (the only access model): members see what they uploaded plus explicit
shares, tenant admins see and manage everything."""
from __future__ import annotations

import pytest
from conftest import upload

ALPHA = "Alpha quarterly forecast: the lighthouse project budget grows by twelve percent. " * 4
BRAVO = "Bravo field notes: the submarine cable inspection found corrosion near the harbour. " * 4


def add(client, name, text):
    r = upload(client, (name, text.encode(), "text/plain"))
    assert r.status_code == 200, r.text
    return r.json()["documents"][0]


def ids(client):
    body = client.get("/documents").json()
    return {d["id"] for d in body["documents"]}, body["total"]


@pytest.fixture
def two_members(client, login_as):
    alice = login_as("alice@example.com")
    bob = login_as("bob@example.com")
    a = add(alice, "notes.txt", ALPHA)["document_id"]
    b = add(bob, "field.txt", BRAVO)["document_id"]
    return alice, bob, a, b


def membership_id(admin, email):
    return next(m["membership_id"] for m in admin.get("/admin/members").json()["members"] if m["email"] == email)


def test_member_can_upload_but_sees_no_tenant_wide_numbers(login_as):
    member = login_as("carol@example.com")
    info = member.get("/auth/session").json()
    assert "document_visibility" not in info
    assert "manage_documents" in info["permissions"]
    assert "view_analytics" not in info["permissions"] and "manage_users" not in info["permissions"]
    assert member.get("/index/stats").status_code == 403  # tenant-wide numbers stay admin-only
    assert member.get("/ingestion/metrics").json()["jobs_total"] == 0  # pipeline totals: own jobs only


def test_pipeline_metrics_cover_exactly_the_jobs_each_caller_can_see(two_members, client, login_as):
    alice, bob, a, b = two_members
    mine = alice.get("/ingestion/metrics").json()
    listed = alice.get("/ingestion/jobs").json()
    assert mine["jobs_total"] == listed["total"] == 1  # Bob's upload is not counted
    assert mine["totals"]["documents_received"] == 1
    detail = alice.get(f"/ingestion/jobs/{listed['jobs'][0]['id']}").json()
    assert mine["totals"]["chunks_persisted"] == detail["metrics"]["chunks_persisted"] > 0
    failed = upload(alice, ("empty.txt", b"   ", "text/plain"))
    assert failed.status_code == 400  # no extractable text: a failed job of Alice's
    mine = alice.get("/ingestion/metrics").json()
    assert mine["jobs_total"] == 2 and mine["jobs_by_status"].get("failed") == 1
    assert bob.get("/ingestion/metrics").json()["jobs_by_status"].get("failed") is None  # not Bob's failure

    everyone = client.get("/ingestion/metrics").json()  # tenant admins: the whole workspace
    assert everyone["jobs_total"] == client.get("/ingestion/jobs").json()["total"] == 3
    manager = login_as("dana@example.com", "knowledge_manager", all_domains=True)
    assert manager.get("/ingestion/metrics").json()["jobs_total"] == 3  # tenant-wide access


def test_members_see_only_their_own_documents(two_members, client):
    alice, bob, a, b = two_members
    assert ids(alice) == ({a}, 1)
    assert ids(bob) == ({b}, 1)
    # Someone else's document is indistinguishable from a missing one.
    for path in (f"/documents/{a}", f"/documents/{a}/chunks", f"/documents/{a}/parents"):
        hidden, missing = bob.get(path), bob.get(path.replace(a, "does-not-exist"))
        assert hidden.status_code == missing.status_code == 404
    # The admin (owner of the workspace) sees everything and who uploaded it.
    docs = {d["id"]: d for d in client.get("/documents").json()["documents"]}
    assert set(docs) == {a, b}
    assert docs[a]["uploaded_by"] == "alice@example.com"
    assert client.get(f"/documents/{b}").json()["uploaded_by"] == "bob@example.com"


def test_answers_only_use_the_askers_documents(two_members, overrides):
    alice, bob, a, b = two_members
    overrides.llm.answer = "From your notes [1]."
    body = bob.get("/ask", params={"query": "lighthouse budget forecast submarine cable", "k": 8}).json()
    assert {sd["metadata"]["document_id"] for sd in body["source_documents"]} == {b}
    assert "lighthouse" not in overrides.llm.last_prompt.split("Question:")[0]
    assert bob.get("/ask", params={"query": "budget", "document_id": a}).status_code == 404


def test_same_filename_and_content_stay_separate_per_uploader(two_members, client):
    alice, bob, a, b = two_members
    # Bob uploads a file with Alice's name and content: he gets his own new document.
    item = add(bob, "notes.txt", ALPHA)
    assert item["outcome"] == "created" and item["document_id"] not in (a, b)
    assert ids(alice) == ({a}, 1)
    # Alice re-uploading her own content is still detected as a duplicate of her document.
    again = add(alice, "copy.txt", ALPHA)
    assert again["outcome"] == "duplicate" and again["document_id"] == a
    # A new version of her file replaces her document, never Bob's.
    changed = add(alice, "notes.txt", ALPHA + " Revised.")
    assert changed["outcome"] == "new_version" and changed["document_id"] == a
    assert len(client.get("/documents").json()["documents"]) == 3


def test_only_uploader_or_admin_can_change_a_document(two_members, client):
    alice, bob, a, b = two_members
    assert bob.delete(f"/documents/{a}").status_code == 404
    assert bob.post(f"/documents/{a}/reindex").status_code == 404
    # Shared read-only by the admin: Bob can read it but still not change it.
    r = client.put(f"/documents/{a}/access",
                   json={"entries": [{"membership_id": membership_id(client, "bob@example.com"), "effect": "allow"}]})
    assert r.status_code == 200, r.text
    reasons = {m["email"]: m["reason"] for m in r.json()["members"]}
    assert reasons["alice@example.com"] == "owner" and reasons["bob@example.com"] == "allowed_override"
    assert bob.get(f"/documents/{a}").status_code == 200
    denied = bob.delete(f"/documents/{a}")
    assert denied.status_code == 403 and denied.json()["code"] == "not_owner"
    # Owners manage their own documents; admins manage everyone's.
    assert alice.post(f"/documents/{a}/reindex").status_code == 200
    assert client.delete(f"/documents/{b}").status_code == 200
    assert ids(bob)[1] == 1  # only the shared document is left for Bob


def test_ingestion_jobs_are_private(two_members, client):
    alice, bob, a, b = two_members
    alice_jobs = {j["id"] for j in alice.get("/ingestion/jobs").json()["jobs"]}
    bob_jobs = {j["id"] for j in bob.get("/ingestion/jobs").json()["jobs"]}
    assert alice_jobs and bob_jobs and not alice_jobs & bob_jobs
    assert bob.get(f"/ingestion/jobs/{next(iter(alice_jobs))}").status_code == 404
    assert alice_jobs | bob_jobs <= {j["id"] for j in client.get("/ingestion/jobs").json()["jobs"]}
