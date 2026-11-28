"""Sign-up with admin approval, and member activity for workspace admins."""
from __future__ import annotations

from conftest import CSRF, PASSWORD, upload
from fastapi.testclient import TestClient
from sqlalchemy import select

from smartdocs_ai import main
from smartdocs_ai.db.models import AuditEvent, User

NEW = "new.person@example.com"


def request_access(email=NEW, password="a long enough password"):
    with TestClient(main.app, headers=CSRF) as c:
        return c.post("/auth/register", json={"email": email, "password": password, "display_name": "New Person"})


def login(email, password="a long enough password"):
    with TestClient(main.app, headers=CSRF) as c:
        return c.post("/auth/login", json={"email": email, "password": password})


def test_a_requested_account_cannot_sign_in_until_an_admin_approves_it(client):
    r = request_access()
    assert r.status_code == 202 and "administrator will review" in r.json()["message"]
    pending = login(NEW)
    assert pending.status_code == 401 and pending.json()["code"] == "pending_approval"
    assert login(NEW, "a wrong password here").json()["code"] == "invalid_credentials"  # no hint without the password

    members = client.get("/admin/members").json()["members"]
    request = next(m for m in members if m["email"] == NEW)
    assert request["status"] == "pending"
    approved = client.post(f"/admin/members/{request['membership_id']}/approve", json={"role": "knowledge_manager"})
    assert approved.status_code == 200 and approved.json()["status"] == "active" and approved.json()["role"] == "knowledge_manager"
    assert login(NEW).status_code == 200
    assert client.post(f"/admin/members/{request['membership_id']}/approve", json={"role": "member"}).status_code == 409


def test_rejecting_a_request_removes_the_account_and_the_form_reveals_nothing(client, session_factory):
    assert request_access().status_code == 202
    again = request_access()  # same reply for an e-mail that already has an account
    assert again.status_code == 202 and again.json() == request_access(email="tester@example.com").json()
    request = next(m for m in client.get("/admin/members").json()["members"] if m["email"] == NEW)
    assert client.post(f"/admin/members/{request['membership_id']}/reject").status_code == 204
    with session_factory() as s:
        assert s.scalar(select(User).where(User.email == NEW)) is None
    assert login(NEW).json()["code"] == "invalid_credentials"


def test_sign_up_rejects_weak_passwords_and_can_be_switched_off(client, settings):
    from dataclasses import replace

    from smartdocs_ai.config import get_settings

    assert request_access(password="short").status_code == 400
    main.app.dependency_overrides[get_settings] = lambda: replace(settings, self_signup=False)
    assert request_access().status_code == 403


def test_admins_see_what_each_member_did(client, login_as, session_factory):
    member = login_as("worker@example.com", role="knowledge_manager")
    assert upload(member, ("notes.md", b"# Notes\n\nThe gateway rotates keys monthly.\n", "text/markdown")).status_code == 200
    member.get("/ask", params={"query": "How often are keys rotated?"})
    member.post("/auth/logout")

    people = {m["email"]: m for m in client.get("/admin/activity").json()["members"]}
    worker = people["worker@example.com"]
    assert worker["questions"] == 1 and worker["uploads"] == 1 and worker["sign_ins"] == 1
    timeline = client.get(f"/admin/activity/{worker['user_id']}").json()
    kinds = [e["kind"] for e in timeline["events"]]
    assert kinds[0] == "sign_out" and {"question", "upload", "sign_in"} <= set(kinds)
    question = next(e for e in timeline["events"] if e["kind"] == "question")
    assert question["title"] == "How often are keys rotated?"
    assert next(e for e in timeline["events"] if e["kind"] == "upload")["title"] == "Uploaded notes.md"
    only = client.get(f"/admin/activity/{worker['user_id']}", params={"kind": "question"}).json()["events"]
    assert {e["kind"] for e in only} == {"question"}
    with session_factory() as s:  # the admin's look is itself audited
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "admin.activity_viewed"))


def test_activity_is_for_workspace_admins_only(client, login_as):
    member = login_as("reader@example.com")
    assert member.get("/admin/activity").status_code == 403
    uid = next(m["user_id"] for m in client.get("/admin/activity").json()["members"] if m["email"] == "reader@example.com")
    assert member.get(f"/admin/activity/{uid}").status_code == 403
    other = login_as("boss@other.example", role="tenant_admin", tenant="other")
    assert other.get(f"/admin/activity/{uid}").status_code == 404  # another workspace's members are not visible
