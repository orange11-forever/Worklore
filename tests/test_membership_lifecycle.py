import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from worklore.identity.accounts import Actor, add_member, create_account, resolve_member
from worklore.identity.policy import PolicyDenied, owned_draft, read_delegated_fields
from worklore.identity.session import SESSION_COOKIE, find_account_session
from worklore.organizations.invitations import accept_invite, issue_invite
from worklore.organizations.members import change_member, transfer_ownership
from worklore.organizations.workspaces import create_org


def member(tx, login):
    return tx.execute(
        """SELECT m.* FROM org_memberships m JOIN accounts c ON c.id = m.account_id
           JOIN organizations o ON o.id = m.org_id
           WHERE o.slug = 'pilot' AND c.login = %s AND m.status <> 'removed'""", (login,),
    ).fetchone()


def actor(m):
    return Actor(m["actor_id"], m["org_id"], "human", None)


def submit(case, login, target, action, **overrides):
    fields = {"action": action, "expected_version": target["version"], "command_id": str(uuid4())}
    return case.post(login, f"/org/members/{target['id']}", **(fields | overrides))


def race(case, *operations):
    ready = Barrier(len(operations), timeout=10)

    def run(operation):
        try:
            with case.app.state.transaction() as tx:
                ready.wait()
                operation(tx)
            return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        return sorted(pool.map(run, operations))


def test_last_owner_race(case):
    with case.app.state.transaction() as tx:
        lin = member(tx, "lin")
        # Two owners with no project responsibilities can leave individually.
        org = create_org(tx, lin["account_id"], "多人所有", uuid4())
        guest = member(tx, "guest")
        add_member(tx, guest["account_id"], org, "owner")
        owners = tx.execute("SELECT * FROM org_memberships WHERE org_id = %s", (org,)).fetchall()

    def leave(m):
        return lambda tx: change_member(tx, actor(m), m["id"], "leave", m["version"])

    assert race(case, *map(leave, owners)) == [200, 409]
    with case.app.state.transaction() as tx:
        active_owners = tx.execute(
            """SELECT count(*) AS count FROM org_memberships m
               JOIN actors a ON a.id = m.actor_id JOIN accounts c ON c.id = m.account_id
               WHERE m.org_id = %s AND m.role = 'owner' AND m.status = 'active' AND a.enabled AND c.enabled""",
            (org,),
        ).fetchone()["count"]
        assert active_owners >= 1


def test_competing_transfers_recheck_owner(case):
    with case.app.state.transaction() as tx:
        lin, chen, guest = (member(tx, name) for name in ("lin", "chen", "guest"))
        owner = actor(lin)
    assert race(
        case,
        lambda tx: transfer_ownership(tx, owner, chen["id"]),
        lambda tx: transfer_ownership(tx, owner, guest["id"]),
    ) == [200, 403]
    with case.app.state.transaction() as tx:
        assert member(tx, "lin")["role"] == "admin"
        assert member(tx, "lin")["version"] == 2
        assert sorted(member(tx, n)["role"] for n in ("chen", "guest")) == ["member", "owner"]
        assert tx.execute("SELECT count(*) AS n FROM membership_events").fetchone()["n"] == 1


def test_transfer_replay_and_failed_project_handoff_are_atomic(case):
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    with case.app.state.transaction() as tx:
        lin, chen = member(tx, "lin"), member(tx, "chen")
        invite = issue_invite(tx, actor(lin))
    command_id = str(uuid4())
    for _ in range(2):
        assert submit(case, "lin", chen, "transfer", command_id=command_id).status_code == 303
    assert submit(case, "lin", chen, "transfer").status_code == 403
    with case.app.state.transaction() as tx:
        former = member(tx, "lin")
        assert former["role"] == "admin" and member(tx, "chen")["role"] == "owner"
        assert tx.execute("SELECT count(*) AS n FROM membership_events").fetchone()["n"] == 1
        before = find_account_session(tx, client.cookies[SESSION_COOKIE])
        # The former owner is still the sole owner of the pilot project.
        with pytest.raises(HTTPException) as blocked:
            change_member(tx, actor(former), former["id"], "leave", former["version"])
        assert blocked.value.status_code == 409
        assert find_account_session(tx, client.cookies[SESSION_COOKIE]) == before
        pending = tx.execute("SELECT revoked_at FROM invitations WHERE id = %s", (invite.id,)).fetchone()
        assert pending["revoked_at"] is None
        assert member(tx, "lin") == former
        assert tx.execute("SELECT count(*) AS n FROM membership_events").fetchone()["n"] == 1


def test_leave_rejoin_is_fresh(case):
    assert case.login("chen").status_code == 303
    client = case.clients["chen"]
    with case.app.state.transaction() as tx:
        lin, chen = member(tx, "lin"), member(tx, "chen")
        owner = actor(lin)
        departed_actor_id = chen["actor_id"]
        old_assistant = tx.execute("SELECT id FROM actors WHERE owner_id = %s", (departed_actor_id,)).fetchone()
        assert old_assistant
        used = issue_invite(tx, owner)
        assert accept_invite(tx, chen["account_id"], used.token) == chen["id"]
        unclaimed = issue_invite(tx, owner)
        targeted = issue_invite(tx, owner, chen["account_id"])
    result = submit(case, "chen", chen, "leave")
    assert result.status_code == 303 and result.headers["location"] == "/organizations"
    assert client.get("/account").status_code == 200
    assert client.get("/org/members", follow_redirects=False).status_code == 303
    for invite, code in [(used, 409), (unclaimed, 404), (targeted, 404)]:
        retry = case.post("chen", "/invitations/accept", token=invite.token, command_id=str(uuid4()))
        assert retry.status_code == code
    with case.app.state.transaction() as tx:
        assert accept_invite(tx, lin["account_id"], unclaimed.token) == lin["id"]
        invite = issue_invite(tx, owner)
    assert case.post("chen", "/invitations/accept", token=invite.token, command_id=str(uuid4())).status_code == 303
    with case.app.state.transaction() as tx:
        fresh = member(tx, "chen")
        new_actor_id = fresh["actor_id"]
        assert fresh["id"] != chen["id"] and fresh["role"] == "member" and fresh["version"] == 1
        assert new_actor_id != departed_actor_id
        assert not tx.execute(
            "SELECT 1 FROM actors WHERE id IN (%s, %s) AND enabled", (old_assistant["id"], departed_actor_id),
        ).fetchone()
        assert tx.execute("SELECT id FROM actors WHERE owner_id = %s AND enabled", (new_actor_id,)).fetchone()
        assert not tx.execute(
            "SELECT 1 FROM project_members WHERE actor_id IN (%s, %s)", (departed_actor_id, new_actor_id),
        ).fetchone()
        with pytest.raises(HTTPException):
            change_member(tx, owner, chen["id"], "resume", 2)


def test_pre_departure_invite_cannot_win_a_race_with_leave(case):
    with case.app.state.transaction() as tx:
        guest = member(tx, "guest")
        code = issue_invite(tx, actor(member(tx, "lin"))).token
    results = race(
        case,
        lambda tx: accept_invite(tx, guest["account_id"], code),
        lambda tx: change_member(tx, actor(guest), guest["id"], "leave", guest["version"]),
    )
    # The invite either resolves to the original membership or is rejected.
    assert results in ([200, 200], [200, 404])
    with case.app.state.transaction() as tx:
        assert member(tx, "guest") is None
        [departed] = tx.execute(
            "SELECT id, status, removed_at FROM org_memberships WHERE account_id = %s",
            (guest["account_id"],),
        ).fetchall()
        assert departed["id"] == guest["id"] and departed["removed_at"] and departed["status"] == "removed"


def test_two_devices_leaving_clear_both_contexts(case):
    assert case.login("guest").status_code == 303
    first = case.clients["guest"]
    assert case.login("guest", client=TestClient(case.app)).status_code == 303
    second = case.clients["guest"]
    with case.app.state.transaction() as tx:
        guest = member(tx, "guest")
        old = [find_account_session(tx, client.cookies[SESSION_COOKIE]) for client in (first, second)]
    ready = Barrier(2, timeout=10)

    def leave(client, session):
        ready.wait()
        return client.post(f"/org/members/{guest['id']}", data={
            "action": "leave", "command_id": str(uuid4()), "expected_version": 1,
            "context_version": session.context_version, "csrf_token": session.csrf_token,
        }, follow_redirects=False).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(leave, [first, second], old)) == [303, 409]
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT count(*) AS n FROM membership_events").fetchone()["n"] == 1
        for client, previous in zip([first, second], old, strict=True):
            session = find_account_session(tx, client.cookies[SESSION_COOKIE])
            assert session.actor is None and session.account_id == previous.account_id
            assert session.csrf_token != previous.csrf_token and session.context_version == previous.context_version + 1


def delegated_draft(case, chen):
    with case.app.state.transaction() as tx:
        assistant = Actor(**tx.execute(
            "SELECT id, org_id, kind, owner_id FROM actors WHERE owner_id = %s", (chen["actor_id"],),
        ).fetchone())
        project = tx.execute("SELECT id FROM projects WHERE org_id = %s", (chen["org_id"],)).fetchone()["id"]
    draft = case.post("chen", "/drafts", command_id=str(uuid4()), expected_version=1, goal="仅限本人")
    assert draft.status_code == 303
    draft_id = draft.headers["location"].split("draft_id=")[1]
    grant = case.post(
        "chen", "/grants", command_id=str(uuid4()), expected_version=1, draft_id=draft_id,
        project_id=str(project), assistant_id=str(assistant.id), fields=["goal"], minutes=30, call_limit=5,
    )
    assert grant.status_code == 303
    with case.app.state.transaction() as tx:
        assert read_delegated_fields(tx, assistant, draft_id, project)[1] == {"goal": "仅限本人"}
    return assistant, draft_id, project


def test_organization_removal_is_local(case):
    for name in ("lin", "chen"):
        assert case.login(name).status_code == 303
    first = case.clients["chen"]
    with case.app.state.transaction() as tx:
        chen = member(tx, "chen")
    assistant, draft_id, project = delegated_draft(case, chen)
    assert case.login("chen", client=TestClient(case.app)).status_code == 303
    second = case.clients["chen"]
    assert case.post("chen", "/organizations", command_id=str(uuid4()), name="另一组织").status_code == 303

    def session(tx, client):
        return find_account_session(tx, client.cookies[SESSION_COOKIE])

    with case.app.state.transaction() as tx:
        before = session(tx, first)
        other = session(tx, second)
        assert before.actor.org_id != other.actor.org_id
    assert submit(case, "lin", chen, "remove").status_code == 303
    with case.app.state.transaction() as tx:
        after = session(tx, first)
        assert after.actor is None and after.csrf_token != before.csrf_token
        assert after.context_version == before.context_version + 1
        other_org_access_unchanged = session(tx, second) == other
        assert other_org_access_unchanged
        revoked_grants_are_inactive = tx.execute(
            "SELECT bool_and(revoked_at IS NOT NULL) AS revoked FROM private_grants WHERE owner_id = %s",
            (chen["actor_id"],),
        ).fetchone()["revoked"]
        assert revoked_grants_are_inactive
        with pytest.raises(PolicyDenied):
            read_delegated_fields(tx, assistant, draft_id, project)
        with pytest.raises(PolicyDenied):
            owned_draft(tx, actor(chen), draft_id)
    assert second.get("/org/members").status_code == 200
    assert second.get(f"/private?draft_id={draft_id}").status_code == 404
    stale = first.post("/drafts", data={
        "command_id": str(uuid4()), "expected_version": 1, "goal": "失效表单",
        "csrf_token": before.csrf_token, "context_version": before.context_version,
    })
    assert stale.status_code == 409


def test_suspend_revoke_resume_keeps_project_and_draft(case):
    for name in ("lin", "chen"):
        assert case.login(name).status_code == 303
    with case.app.state.transaction() as tx:
        chen = member(tx, "chen")
        lin = actor(member(tx, "lin"))
    assistant, draft_id, project = delegated_draft(case, chen)
    assert submit(case, "lin", chen, "suspend").status_code == 303
    with case.app.state.transaction() as tx:
        suspended = member(tx, "chen")
        assert suspended["status"] == "suspended" and suspended["version"] == 2
        with pytest.raises(HTTPException):
            resolve_member(tx, chen["account_id"], chen["org_id"])
        with pytest.raises(HTTPException):
            transfer_ownership(tx, lin, chen["id"])
        with pytest.raises(PolicyDenied):
            read_delegated_fields(tx, assistant, draft_id, project)
    assert submit(case, "lin", suspended, "resume").status_code == 303
    with case.app.state.transaction() as tx:
        resumed = member(tx, "chen")
        assert resumed["actor_id"] == chen["actor_id"] and resumed["status"] == "active"
        assert tx.execute("SELECT 1 FROM project_members WHERE actor_id = %s", (chen["actor_id"],)).fetchone()
        assert owned_draft(tx, actor(chen), draft_id)["goal"] == "仅限本人"
        with pytest.raises(PolicyDenied):
            read_delegated_fields(tx, assistant, draft_id, project)
    assert case.me("chen") == ""
    assert case.post("chen", "/session/organization", org_id=str(chen["org_id"])).status_code == 303
    assert case.me("chen") == str(chen["actor_id"])


def test_admin_permission_and_private_draft_boundary(case):
    for name in ("lin", "chen", "guest"):
        assert case.login(name).status_code == 303
    with case.app.state.transaction() as tx:
        lin, chen, guest = (member(tx, name) for name in ("lin", "chen", "guest"))
    created = case.post("lin", "/drafts", command_id=str(uuid4()), expected_version=1, goal="个人目标")
    assert created.status_code == 303
    path = created.headers["location"]
    assert submit(case, "guest", chen, "suspend", role="owner", actor_id=str(lin["actor_id"])).status_code == 403
    assert submit(case, "lin", chen, "promote").status_code == 303
    assistant, own_draft, project = delegated_draft(case, chen)
    for name in ("chen", "guest"):
        response = case.clients[name].get(path)
        assert response.status_code == 404 and "个人目标" not in response.text
    for action in ("promote", "transfer", "demote"):
        assert submit(case, "chen", guest, action).status_code == 403
    assert submit(case, "chen", lin, "remove").status_code == 403
    assert submit(case, "chen", guest, "leave").status_code == 403
    assert submit(case, "chen", guest, "remove").status_code == 303
    with case.app.state.transaction() as tx:
        with pytest.raises(PolicyDenied):
            owned_draft(tx, actor(guest), path.split("draft_id=")[1])
        admin = member(tx, "chen")
        invite = issue_invite(tx, actor(admin))
    assert submit(case, "lin", admin, "demote").status_code == 303
    assert case.clients["chen"].get("/invitations").status_code == 404
    with case.app.state.transaction() as tx:
        with pytest.raises(HTTPException):
            accept_invite(tx, guest["account_id"], invite.token)
        assert member(tx, "chen")["role"] == "member"
        assert read_delegated_fields(tx, assistant, own_draft, project)[1] == {"goal": "仅限本人"}
        assert not tx.execute(
            "SELECT 1 FROM command_receipts WHERE authority::text LIKE '%个人目标%'"
        ).fetchone()


def test_member_form_search_scope_replay_and_version(case):
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    with case.app.state.transaction() as tx:
        lin, chen = member(tx, "lin"), member(tx, "chen")
        twin = create_account(tx, "twin", "陈舟", str(uuid4()))
        add_member(tx, twin, lin["org_id"], "member")
        other = create_org(tx, twin, "外部组织", uuid4())
        foreign = tx.execute("SELECT * FROM org_memberships WHERE org_id = %s", (other,)).fetchone()
    page = client.get("/org/members", params={"q": "陈舟"})
    assert page.status_code == 200 and "@chen" in page.text and "@twin" in page.text
    assert 'data-login="lin"' not in page.text and "外部组织" not in page.text
    assert 'data-login="twin"' not in client.get("/org/members?q=CHEN").text
    assert submit(case, "lin", foreign, "suspend").status_code == 404
    assert submit(case, "lin", lin, "leave").status_code == 409
    path = f"/org/members/{chen['id']}"
    forms = re.findall(f'action="{path}"[^>]*>(.*?)</form>', page.text, re.DOTALL)
    form = next(body for body in forms if 'name="action" value="promote"' in body)
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]+)"', form))
    assert fields["expected_version"] == "1"
    assert client.post(path, data=fields | {"csrf_token": "x"}).status_code == 403
    assert client.post(path, data=fields | {"context_version": 2}).status_code == 409
    assert client.post(path, data=fields | {"action": "other"}).status_code == 422
    for _ in range(2):
        assert client.post(path, data=fields, follow_redirects=False).status_code == 303
    assert client.post(path, data=fields | {"action": "remove"}).status_code == 409
    assert submit(case, "lin", chen, "suspend").status_code == 409
    with case.app.state.transaction() as tx:
        [receipt] = tx.execute("SELECT * FROM command_receipts").fetchall()
        assert receipt["result_id"] == chen["id"] and receipt["result_version"] == 2
        assert receipt["authority"]["role"] == "owner" and receipt["authority"]["membership_version"] == 1
        assert tx.execute("SELECT count(*) AS n FROM membership_events").fetchone()["n"] == 1
        assert member(tx, "chen")["role"] == "admin"


def test_member_search_is_paginated_and_literal(case):
    with case.app.state.transaction() as tx:
        org = member(tx, "lin")["org_id"]
        for i in range(21):
            account_id = create_account(tx, f"team-{i:02}", "同名成员", str(uuid4()))
            add_member(tx, account_id, org, "member")
    assert case.login("guest").status_code == 303
    client = case.clients["guest"]
    for page, size in [(1, 20), (2, 1)]:
        response = client.get("/org/members", params={"q": "同名", "page": page})
        assert response.status_code == 200
        assert response.text.count("data-member-id=") == size
        assert ('rel="next"' in response.text) == (page == 1)
        assert ('rel="prev"' in response.text) == (page == 2)
        assert 'name="action"' not in response.text
    assert "没有匹配的成员" in client.get("/org/members", params={"q": "%"}).text
    assert client.get("/org/members?page=0").status_code == 422
    assert client.get("/org/members?q=%00").status_code == 422
