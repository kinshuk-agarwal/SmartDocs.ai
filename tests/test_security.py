"""Authentication, tenant isolation and authorization (explicit grants only, never classification)."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import ADMIN_EMAIL, CSRF, PASSWORD, make_member, signed_in, upload
from fastapi.testclient import TestClient
from sqlalchemy import select

from smartdocs_ai import main
from smartdocs_ai.config import get_settings
from smartdocs_ai.db import ensure_tenant
from smartdocs_ai.db.base import utcnow
from smartdocs_ai.db.models import AuthSession, Membership, User

# Distinct vocabularies so retrieval tests know which document a passage came from.
ARCH = "Architecture overview: the gateway routes requests to the billing service over gRPC. " * 4
OPS = "Operations runbook: restart the billing service and drain the queue during maintenance. " * 4
SEC = "Security standard: the billing service rotates signing keys every thirty days under audit. " * 4
BOTH = "Authentication architecture: the identity gateway validates tokens for the billing service. " * 4
IAM = "Access review: privileged billing accounts are reviewed quarterly by the identity team. " * 4
UNCLASSIFIED = "Loose notes about the billing service roadmap and future invoicing ideas. " * 4


def domain_id(client, key):
    return next(d["id"] for d in client.get("/taxonomy/domains").json()["domains"] if d["key"] == key)


def add_doc(client, name, text, *keys):
    doc = upload(client, (name, text.encode(), "text/plain")).json()["documents"][0]["document_id"]
    if keys:
        r = client.patch(f"/documents/{doc}/classification",
                         json={"domains": [{"domain_id": domain_id(client, k)} for k in keys]})
        assert r.status_code == 200, r.text
    return doc


@pytest.fixture
def corpus(client):
    """Admin-created documents across domains (keys: arch, ops, sec, both=arch+sec, iam, none)."""
    return {
        "arch": add_doc(client, "arch.txt", ARCH, "architectural"),
        "ops": add_doc(client, "ops.txt", OPS, "operational"),
        "sec": add_doc(client, "sec.txt", SEC, "security_and_compliance"),
        "both": add_doc(client, "both.txt", BOTH, "architectural", "security_and_compliance"),
        "iam": add_doc(client, "iam.txt", IAM, "security_and_compliance.identity_and_access_management"),
        "none": add_doc(client, "none.txt", UNCLASSIFIED),
    }


def membership_id(client, email):
    return next(m["membership_id"] for m in client.get("/admin/members").json()["members"] if m["email"] == email)


def share(client, document_id, email, effect="allow"):
    """Set one member's explicit permission on a document (tenant admin), keeping the others."""
    current = [e for e in client.get(f"/documents/{document_id}/access").json()["members"] if e["override"]]
    entries = [{"membership_id": e["membership_id"], "effect": e["override"]} for e in current
               if e["email"] != email] + [{"membership_id": membership_id(client, email), "effect": effect}]
    r = client.put(f"/documents/{document_id}/access", json={"entries": entries})
    assert r.status_code == 200, r.text


def visible(c):
    return {d["id"] for d in c.get("/documents", params={"limit": 200}).json()["documents"]}


# --------------------------------------------------------------------------- authentication


PUBLIC = {("POST", "/auth/login"), ("POST", "/auth/logout"), ("POST", "/auth/register"), ("GET", "/health")}


def test_every_api_route_requires_a_session(anon):
    checked = 0
    for route in main.app.routes:
        methods = getattr(route, "methods", None) or set()
        path = getattr(route, "path", "")
        if path.startswith(("/docs", "/redoc", "/openapi")):
            continue
        for method in methods - {"HEAD", "OPTIONS"}:
            if (method, path) in PUBLIC:
                continue
            url = path.replace("{", "").replace("}", "")  # any value: auth runs before lookups
            r = anon.request(method, url, json={} if method in {"POST", "PUT", "PATCH"} else None)
            assert r.status_code == 401, (method, path, r.status_code, r.text)
            assert r.json()["code"] == "not_authenticated"
            checked += 1
    assert checked > 30


def test_login_logout_and_password_storage(anon, session_factory):
    make_member(session_factory, "ana@example.com")
    r = anon.post("/auth/login", json={"email": "ANA@example.com ", "password": PASSWORD})
    assert r.status_code == 200
    info = r.json()
    assert info["user"]["email"] == "ana@example.com" and info["role"] == "member"
    assert "use_assistant" in info["permissions"] and "manage_users" not in info["permissions"]
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert anon.get("/auth/session").status_code == 200
    with session_factory() as s:
        stored = s.scalar(select(User.password_hash).where(User.email == "ana@example.com"))
        assert stored.startswith("scrypt$") and PASSWORD not in stored
        assert s.scalar(select(AuthSession.token_hash)) not in anon.cookies.values()  # only the hash is stored
    assert anon.post("/auth/logout").status_code == 204
    assert anon.get("/auth/session").status_code == 401
    assert anon.get("/documents").status_code == 401


def test_failed_logins_are_generic_and_throttled(anon, session_factory):
    make_member(session_factory, "bo@example.com")
    wrong = anon.post("/auth/login", json={"email": "bo@example.com", "password": "not the password"})
    unknown = anon.post("/auth/login", json={"email": "nobody@example.com", "password": "not the password"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": "Invalid e-mail or password", "code": "invalid_credentials"}
    for _ in range(4):
        anon.post("/auth/login", json={"email": "bo@example.com", "password": "nope nope nope"})
    r = anon.post("/auth/login", json={"email": "bo@example.com", "password": PASSWORD})
    assert (r.status_code, r.json()["code"]) == (429, "too_many_attempts")


def test_invalid_expired_and_idle_sessions_are_rejected(client, session_factory, anon):
    anon.cookies.set("smartdocs_session", "forged-token")
    r = anon.get("/documents")
    assert (r.status_code, r.json()["code"]) == (401, "session_invalid")

    with session_factory() as s:
        session = s.scalars(select(AuthSession).where(AuthSession.revoked_at.is_(None))).first()
        session.expires_at = utcnow() - timedelta(seconds=1)
        s.commit()
    r = client.get("/documents")
    assert (r.status_code, r.json()["code"]) == (401, "session_expired")

    c = signed_in(ADMIN_EMAIL)
    with session_factory() as s:
        for session in s.scalars(select(AuthSession).where(AuthSession.revoked_at.is_(None))):
            session.last_seen_at = utcnow() - timedelta(hours=3)  # idle longer than SESSION_IDLE_MINUTES
        s.commit()
    assert c.get("/documents").json()["code"] == "session_expired"
    c.__exit__(None, None, None)


def test_password_change_ends_other_sessions(app_overrides, session_factory):
    make_member(session_factory, "cy@example.com")
    first, second = signed_in("cy@example.com"), signed_in("cy@example.com")
    r = first.post("/auth/password", json={"current_password": PASSWORD, "new_password": "a brand new passphrase"})
    assert r.status_code == 204
    assert first.get("/auth/session").status_code == 200  # the session that changed it survives
    assert second.get("/auth/session").status_code == 401
    r = first.post("/auth/password", json={"current_password": "wrong", "new_password": "another new passphrase"})
    assert r.json()["code"] == "invalid_password"
    r = first.post("/auth/password", json={"current_password": "a brand new passphrase", "new_password": "short"})
    assert r.json()["code"] == "weak_password"
    for c in (first, second):
        c.__exit__(None, None, None)


def test_state_changes_need_the_csrf_header(client):
    r = client.post("/auth/logout", headers={"X-SmartDocs-Client": ""})
    assert (r.status_code, r.json()["code"]) == (403, "csrf_check_failed")
    bare = TestClient(main.app)  # same cookies would be sent by a cross-site form; no custom header
    bare.cookies = client.cookies
    r = bare.delete("/documents/anything")
    assert (r.status_code, r.json()["code"]) == (403, "csrf_check_failed")
    assert bare.get("/auth/session").status_code == 200  # reads are not affected


def test_disabling_a_member_ends_their_access(client, login_as):
    member = login_as("dee@example.com")
    assert member.get("/auth/session").status_code == 200
    r = client.patch(f"/admin/members/{membership_id(client, 'dee@example.com')}", json={"status": "disabled"})
    assert r.status_code == 200
    assert member.get("/documents").status_code == 401
    r = member.post("/auth/login", json={"email": "dee@example.com", "password": PASSWORD})
    assert r.status_code == 401


# --------------------------------------------------------------------------- tenants


def test_tenants_are_isolated_and_tenant_ids_from_clients_are_ignored(client, corpus, login_as, session_factory):
    other_admin = login_as("eve@globex.example", "tenant_admin", tenant="globex")
    add_doc(other_admin, "globex.txt", "Globex treasury handbook for currency hedging. " * 4)
    assert visible(other_admin) and not visible(other_admin) & set(corpus.values())
    for doc in corpus.values():
        for url in (f"/documents/{doc}", f"/documents/{doc}/chunks", f"/documents/{doc}/classification"):
            r = other_admin.get(url)
            assert (r.status_code, r.json()["detail"]) == (404, f"Document {doc} not found")
    # Forged tenant parameters change nothing: the tenant comes from the session.
    assert visible(other_admin) == {d["id"] for d in other_admin.get(
        "/documents", params={"tenant_id": "default", "tenant": "default"}).json()["documents"]}
    assert other_admin.get("/system/info", params={"tenant_id": "default"}).json()["tenant_id"] == "globex"
    r = other_admin.post("/auth/switch-tenant", json={"tenant_id": "default"})
    assert (r.status_code, r.json()["code"]) == (404, "tenant_not_found")
    answer = other_admin.get("/ask", params={"query": "billing service gateway"}).json()
    assert all(sd["metadata"]["document_id"] not in corpus.values() for sd in answer["source_documents"])
    # Admin endpoints are tenant-scoped too.
    assert ADMIN_EMAIL not in {m["email"] for m in other_admin.get("/admin/members").json()["members"]}
    r = other_admin.patch(f"/admin/members/{membership_id(client, ADMIN_EMAIL)}", json={"role": "member"})
    assert r.status_code == 404


def test_users_with_several_memberships_switch_tenants(client, corpus, session_factory):
    make_member(session_factory, "fay@example.com", "tenant_admin")
    make_member(session_factory, "fay@example.com", "member", tenant="globex")
    c = signed_in("fay@example.com")
    info = c.get("/auth/session").json()
    assert {m["tenant_id"] for m in info["memberships"]} == {"default", "globex"}
    assert visible(c) == set(corpus.values())
    assert c.post("/auth/switch-tenant", json={"tenant_id": "globex"}).json()["role"] == "member"
    assert visible(c) == set()
    assert c.get("/admin/members").status_code == 403  # a member in globex
    c.__exit__(None, None, None)


# --------------------------------------------------------------------------- authorization (explicit grants only)


def test_members_see_only_their_uploads_and_explicit_shares(client, corpus, login_as):
    member = login_as("gil@example.com")
    assert visible(member) == set()  # classified or not, nothing is readable without a grant
    share(client, corpus["arch"], "gil@example.com")
    assert visible(member) == {corpus["arch"]}
    r = member.get(f"/documents/{corpus['both']}")
    assert (r.status_code, r.json()["detail"]) == (404, f"Document {corpus['both']} not found")
    mine = add_doc(member, "gil-notes.txt", "Notes by Gil about the warehouse migration plan. " * 4)
    assert visible(member) == {corpus["arch"], mine}  # uploaders always read their own documents
    assert member.get("/documents").json()["total"] == 2  # counts never include hidden documents


def test_classification_never_changes_access(client, corpus, login_as, session_factory):
    """Reclassifying a document - into any domain, several domains or none - never changes who can
    read it. Legacy domain-scope rows (user_scopes) grant nothing either."""
    from smartdocs_ai.db.models import UserScope

    member = login_as("kai@example.com")
    share(client, corpus["arch"], "kai@example.com")
    before = visible(member)
    assert before == {corpus["arch"]}
    for domains in (["operational"], ["architectural", "security_and_compliance"], []):
        for doc in (corpus["arch"], corpus["ops"]):
            r = client.patch(f"/documents/{doc}/classification",
                             json={"domains": [{"domain_id": domain_id(client, k)} for k in domains]})
            assert r.status_code == 200, r.text
        assert visible(member) == before, domains

    with session_factory() as s:  # a scope row left over from the removed domain mode
        s.add(UserScope(tenant_id="default", membership_id=membership_id(client, "kai@example.com"),
                        domain_id=domain_id(client, "operational"), include_subdomains=True))
        s.commit()
    client.patch(f"/documents/{corpus['ops']}/classification",
                 json={"domains": [{"domain_id": domain_id(client, "operational")}]})
    assert visible(member) == before
    assert member.get(f"/documents/{corpus['ops']}").status_code == 404


def test_document_overrides(client, corpus, login_as):
    member = login_as("ivy@example.com")
    manager = login_as("jo@example.com", "knowledge_manager", all_domains=True)
    mine = add_doc(member, "ivy.txt", "Handover checklist by Ivy for the payments rotation. " * 4)

    share(client, corpus["none"], "ivy@example.com")
    assert corpus["none"] in visible(member)  # explicit allow
    assert visible(manager) >= set(corpus.values())  # explicit "access to all documents" grant
    share(client, corpus["both"], "jo@example.com", "deny")
    assert corpus["both"] not in visible(manager)  # deny beats access to all documents
    assert corpus["both"] in visible(client)  # tenant admins are never filtered
    share(client, mine, "ivy@example.com", "deny")
    assert mine in visible(member)  # an uploader can't be locked out of their own document

    def why(doc):
        return {e["email"]: (e["can_read"], e["reason"]) for e in client.get(f"/documents/{doc}/access").json()["members"]}

    assert why(corpus["none"])["ivy@example.com"] == (True, "allowed_override")
    assert why(corpus["ops"])["ivy@example.com"] == (False, "not_shared")
    assert why(corpus["both"])["jo@example.com"] == (False, "denied_override")
    assert why(corpus["ops"])["jo@example.com"] == (True, "all_domains")
    assert why(corpus["ops"])[ADMIN_EMAIL] == (True, "tenant_admin")
    assert why(mine)["ivy@example.com"] == (True, "owner")
    assert "Classification never" in client.get(f"/documents/{mine}/access").json()["policy"]
    assert member.get(f"/documents/{mine}/access").status_code == 403  # admins only


def test_retrieval_and_citations_only_use_readable_documents(client, corpus, login_as, overrides, settings):
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, answer_context="parent")
    member = login_as("lee@example.com")
    share(client, corpus["ops"], "lee@example.com")
    overrides.llm.answer = "Use the runbook [1]."
    body = member.get("/ask", params={"query": "billing service signing keys audit gateway", "k": 8}).json()
    docs = {sd["metadata"]["document_id"] for sd in body["source_documents"]}
    assert docs == {corpus["ops"]}
    prompt = overrides.llm.last_prompt.split("Question:")[0]  # the excerpts given to the model
    for hidden in ("signing keys", "gRPC", "identity gateway", "privileged billing", "roadmap"):
        assert hidden not in prompt  # nothing from a forbidden document reaches the model
    assert body["source_documents"][0]["metadata"]["context"] == "parent"
    assert body["trace"]["authorized"] == len(body["source_documents"][0]["metadata"]["matched_chunk_ids"])

    # A knowledge-domain scope narrows retrieval; it never widens it to unreadable documents.
    sec_scope = member.get("/ask", params={"query": "signing keys",
                                           "domain_id": domain_id(client, "security_and_compliance")})
    assert sec_scope.status_code == 200 and sec_scope.json()["source_documents"] == []

    # Asking for a hidden document is indistinguishable from asking for a missing one.
    hidden = member.get("/ask", params={"query": "keys", "document_id": corpus["sec"]})
    missing = member.get("/ask", params={"query": "keys", "document_id": "does-not-exist"})
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["detail"] == missing.json()["detail"] == "Document not found"

    nobody = login_as("max@example.com")
    r = nobody.get("/ask", params={"query": "billing service"}).json()
    assert r["source_documents"] == [] and r["trace"]["retrieved"] == 0  # no readable documents: no search at all


def test_parent_expansion_stays_inside_the_authorized_version(client, login_as, overrides, settings):
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, answer_context="parent")
    secret = add_doc(client, "secret.txt", ("Merger plan codename BLUEBIRD acquisition terms. " * 12), "business")
    public = add_doc(client, "public.txt", ("Merger rumours are not confirmed by the company. " * 12), "operational")
    member = login_as("nia@example.com")
    share(client, public, "nia@example.com")
    body = member.get("/ask", params={"query": "merger acquisition terms codename", "k": 8}).json()
    assert {sd["metadata"]["document_id"] for sd in body["source_documents"]} == {public}
    assert all("BLUEBIRD" not in sd["content"] for sd in body["source_documents"])
    assert "BLUEBIRD" not in overrides.llm.last_prompt.split("Question:")[0]
    assert member.get(f"/documents/{secret}/parents").status_code == 404


def test_member_views_count_only_readable_documents(client, corpus, login_as):
    member = login_as("ola@example.com")
    share(client, corpus["ops"], "ola@example.com")
    domains = {d["key"]: d for d in member.get("/taxonomy/domains").json()["domains"]}
    assert {"operational", "architectural", "security_and_compliance"} <= set(domains)  # taxonomy is not secret
    assert domains["operational"]["document_count"] == 1
    assert domains["architectural"]["document_count"] == 0  # ...but counts cover readable documents only
    r = member.get("/documents", params={"domain_id": domain_id(client, "architectural")}).json()
    assert r["total"] == 0 and r["documents"] == []
    for url in ("/index/stats", "/cluster_summary", "/store_info",
                "/taxonomy/templates", "/admin/members", "/queries?scope=all"):
        assert member.get(url).status_code == 403, url
    types = member.get("/taxonomy/document-types").json()["document_types"]
    assert all(t["document_count"] == 0 for t in types)


def test_managers_see_only_permitted_jobs_and_own_their_uploads(client, corpus, login_as):
    manager = login_as("pat@example.com", "knowledge_manager")
    share(client, corpus["ops"], "pat@example.com")
    admin_jobs = {j["id"] for j in client.get("/ingestion/jobs").json()["jobs"]}
    seen = {j["id"] for j in manager.get("/ingestion/jobs").json()["jobs"]}
    assert seen and seen < admin_jobs  # only the jobs of documents they can read
    hidden_job = next(iter(admin_jobs - seen))
    assert manager.get(f"/ingestion/jobs/{hidden_job}").status_code == 404
    assert manager.post(f"/ingestion/jobs/{hidden_job}/retry").status_code == 404

    mine = upload(manager, ("manager-notes.txt", b"Manager notes about the billing queue capacity. " * 4,
                            "text/plain")).json()
    assert mine["job_id"] in {j["id"] for j in manager.get("/ingestion/jobs").json()["jobs"]}
    assert mine["documents"][0]["document_id"] in visible(manager)

    # Same filename as a hidden document: a separate private document; the original is untouched.
    r = upload(manager, ("arch.txt", b"A manager file that happens to share a name. " * 4, "text/plain")).json()
    assert r["documents"][0]["outcome"] == "created" and r["documents"][0]["document_id"] != corpus["arch"]
    assert client.get(f"/documents/{corpus['arch']}").json()["latest_version_number"] == 1
    assert manager.delete(f"/documents/{corpus['sec']}").status_code == 404
    assert manager.post(f"/documents/{corpus['sec']}/reindex").status_code == 404
    r = manager.post(f"/documents/{corpus['ops']}/reindex")  # readable, but not theirs
    assert (r.status_code, r.json()["code"]) == (403, "not_owner")


def test_members_cannot_administer_or_change_others_documents(client, corpus, login_as):
    member = login_as("quin@example.com", all_domains=True)
    doc = corpus["arch"]
    for method, url in [("PATCH", f"/documents/{doc}/classification"), ("POST", "/admin/members"),
                        ("PUT", f"/documents/{doc}/access"), ("GET", "/index/stats")]:
        r = member.request(method, url, json={} if method in ("POST", "PATCH", "PUT") else None)
        assert (r.status_code, r.json()["code"]) == (403, "forbidden"), url
    for method, url in [("POST", f"/documents/{doc}/reindex"), ("DELETE", f"/documents/{doc}")]:
        r = member.request(method, url)
        assert (r.status_code, r.json()["code"]) == (403, "not_owner"), url
    assert member.get(f"/documents/{doc}").status_code == 200  # reading is fine

    manager = login_as("ken@example.com", "knowledge_manager", all_domains=True)
    r = manager.patch(f"/documents/{doc}/classification",
                      json={"domains": [{"domain_id": domain_id(client, "operational")}]})
    assert r.status_code == 200  # knowledge managers classify any document they can read
    assert "view_analytics" in manager.get("/auth/session").json()["permissions"]  # tenant-wide numbers


def test_knowledge_managers_edit_taxonomy_content_tenant_wide(client, login_as):
    manager = login_as("liv@example.com", "knowledge_manager")
    sec = domain_id(client, "security_and_compliance")
    r = manager.patch(f"/taxonomy/domains/{sec}", json={"aliases": ["infosec", "compliance"]})
    assert r.status_code == 200, r.text
    r = manager.post("/taxonomy/domains", json={"name": "Vendor risk", "parent_id": sec})
    assert r.status_code == 201, r.text
    r = manager.post("/taxonomy/domains", json={"name": "Top level attempt"})
    assert r.status_code == 403  # the top level stays with tenant admins


# --------------------------------------------------------------------------- query history


def test_query_history_is_private_except_for_admins(client, corpus, login_as):
    ana = login_as("rae@example.com", all_domains=True)
    bob = login_as("sam@example.com", all_domains=True)
    q = ana.get("/ask", params={"query": "restart billing service"}).json()
    bob.get("/ask", params={"query": "rotate signing keys"})
    mine = ana.get("/queries").json()
    assert [x["query"] for x in mine["queries"]] == ["restart billing service"] and mine["total"] == 1
    detail = ana.get(f"/queries/{q['query_id']}").json()
    assert detail["answer"] == q["answer"] and detail["trace"]["authorized"] >= 1
    assert bob.get(f"/queries/{q['query_id']}").status_code == 404
    assert bob.get("/queries", params={"scope": "all"}).status_code == 403
    everything = client.get("/queries", params={"scope": "all"}).json()
    assert {x["actor"] for x in everything["queries"]} == {"rae@example.com", "sam@example.com"}
    assert client.get(f"/queries/{q['query_id']}").status_code == 200


# --------------------------------------------------------------------------- member administration


def test_member_administration(client, session_factory):
    r = client.post("/admin/members", json={"email": "Tia@Example.com", "display_name": "Tia", "role": "knowledge_manager",
                                            "password": "a long enough password"})
    assert r.status_code == 201 and r.json()["email"] == "tia@example.com"
    r = client.post("/admin/members", json={"email": "tia@example.com", "role": "member"})
    assert r.json()["code"] == "member_exists"
    r = client.post("/admin/members", json={"email": "new@example.com", "role": "member"})
    assert r.json()["code"] == "password_required"
    r = client.post("/admin/members", json={"email": "weak@example.com", "role": "member", "password": "short"})
    assert r.json()["code"] == "weak_password"

    # An account that also belongs to another tenant keeps control of its own password.
    make_member(session_factory, "shared@example.com", "member", tenant="globex")
    r = client.post("/admin/members", json={"email": "shared@example.com", "role": "member", "password": "takeover attempt!"})
    assert r.json()["code"] == "user_exists"
    added = client.post("/admin/members", json={"email": "shared@example.com", "role": "member"}).json()
    r = client.post(f"/admin/members/{added['membership_id']}/password", json={"password": "takeover attempt!"})
    assert r.json()["code"] == "shared_account"

    me = membership_id(client, ADMIN_EMAIL)
    r = client.patch(f"/admin/members/{me}", json={"role": "member"})
    assert (r.status_code, r.json()["code"]) == (409, "last_admin")
    assert client.delete(f"/admin/members/{me}").json()["code"] == "last_admin"

    with session_factory() as s:
        ensure_tenant(s, "globex")
        foreign = s.scalars(select(Membership).where(Membership.tenant_id == "globex")).first()
    r = client.put(f"/admin/members/{added['membership_id']}/scopes", json={"scopes": []})
    assert r.status_code == 404  # domain scopes no longer exist
    assert client.patch(f"/admin/members/{foreign.id}", json={"role": "tenant_admin"}).status_code == 404


def test_bootstrap_admin_and_cli_user_creation(tmp_path, settings, session_factory, monkeypatch, capsys):
    from smartdocs_ai import cli
    from smartdocs_ai.auth import bootstrap_admin

    with session_factory() as s:
        assert bootstrap_admin(s, replace(settings, bootstrap_admin_email="root@example.com",
                                          bootstrap_admin_password="bootstrap password 1")) is True
        assert bootstrap_admin(s, replace(settings, bootstrap_admin_email="again@example.com",
                                          bootstrap_admin_password="bootstrap password 2")) is False  # users exist
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("cli user password 1\n"))
    assert cli.main(["create-user", "--email", "ops@example.com", "--role", "knowledge_manager", "--password-stdin"]) == 0
    with session_factory() as s:
        m = s.scalars(select(Membership).join(User, User.id == Membership.user_id)
                      .where(User.email == "ops@example.com")).one()
        assert (m.role, m.tenant_id) == ("knowledge_manager", "default")
