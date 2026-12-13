from concurrent.futures import ThreadPoolExecutor
from secrets import token_urlsafe
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient


@pytest.mark.parametrize("expired", [False, True])
def test_relogin_does_not_deadlock_a_suspension(case, expired):
    from worklore.identity.session import (
        SESSION_COOKIE,
        find_account_session,
        find_session,
        open_session,
    )
    from worklore.organizations.members import change_member

    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    previous = case.clients["chen"].cookies[SESSION_COOKIE]
    with case.app.state.transaction() as tx:
        admin = find_session(tx, case.clients["lin"].cookies[SESSION_COOKIE]).actor
        member = tx.execute(
            """SELECT m.* FROM org_memberships m JOIN accounts c ON c.id=m.account_id WHERE c.login='chen'"""
        ).fetchone()
        if expired:
            tx.execute("UPDATE sessions SET expires_at=clock_timestamp() WHERE actor_id=%s", (member["actor_id"],))

    with case.app.state.transaction() as login, ThreadPoolExecutor(max_workers=1) as pool:
        with case.app.state.transaction() as manager:
            manager.execute("SELECT 1 FROM sessions WHERE actor_id=%s FOR UPDATE", (member["actor_id"],))
            pending = pool.submit(open_session, login, "chen", case.passwords["chen"], previous)
            deadline = monotonic() + 10
            while not manager.execute(
                "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s)) AS blocked", (login.info.backend_pid,),
            ).fetchone()["blocked"]:
                if pending.done():
                    pending.result()
                    pytest.fail("Re-login did not wait for the previous session")
                assert monotonic() < deadline, "Re-login never reached the session lock"
                sleep(0.01)
            # If login already holds the membership lock, an ordinary suspension
            # would now deadlock. Fail immediately instead of waiting for PostgreSQL.
            manager.execute("SELECT 1 FROM org_memberships WHERE id=%s FOR NO KEY UPDATE NOWAIT", (member["id"],))
            change_member(manager, admin, member["id"], "suspend", member["version"])
        replacement = find_account_session(login, pending.result(timeout=5))
        assert replacement is not None and replacement.actor is None


def test_two_sessions(case):
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    assert case.me("lin") != case.me("chen")
    assert "林悦" in case.home("lin").text
    assert "陈舟" in case.home("chen").text
    assert case.logout("lin").status_code == 204
    assert case.home_status("lin", "chen") == (401, 200)


def test_ignore_forged_identity(case):
    assert case.login("chen").status_code == 303
    assert case.login("lin", actor_id=case.me("chen"), owner_id=case.me("chen")).status_code == 303
    assert case.me("lin") != case.me("chen")
    response = case.clients["lin"].get("/?actor_id=" + case.me("chen"))
    assert 'data-actor-id="' + case.me("lin") + '"' in response.text


def test_csrf_is_required_and_session_bound(case):
    assert case.login("lin", csrf_token="").status_code == 403
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    assert case.logout("lin", csrf=False).status_code == 403
    headers = {"X-CSRF-Token": case.csrf(case.home("chen"))}
    assert case.clients["lin"].delete("/session", headers=headers).status_code == 403
    assert case.home_status("lin", "chen") == (200, 200)


def test_non_member_cannot_see_projects(case):
    assert case.login("lin").status_code == 303
    assert case.login("guest").status_code == 303
    assert "产品研发试点" in case.home("lin").text
    assert "产品研发试点" not in case.home("guest").text
    assert "暂无可见项目" in case.home("guest").text


def test_replayed_cookie_fails_after_logout(case):
    assert case.login("lin").status_code == 303
    token = case.clients["lin"].cookies["worklore_session"]
    assert case.logout("lin").status_code == 204
    client = TestClient(case.app, cookies={"worklore_session": token})
    assert client.get("/").status_code == 401


def test_seed_preserves_passwords_and_ownership(case):
    from worklore.identity.pilot import seed_pilot

    with case.app.state.transaction() as tx:
        seed_pilot(tx, "unused-new-lin-password", "unused-new-chen-password")
        rows = tx.execute(
            """
            SELECT assistant.slug, owner.slug AS owner_slug, member.actor_id
            FROM actors AS assistant
            JOIN actors AS owner ON owner.id = assistant.owner_id
            LEFT JOIN project_members AS member ON member.actor_id = assistant.id
            ORDER BY owner.slug
            """
        ).fetchall()
        assert [row["owner_slug"] for row in rows] == ["chen", "guest", "lin"]
        assert all(row["actor_id"] is None for row in rows)
        assert tx.execute("SELECT count(*) AS count FROM actors").fetchone()["count"] == 9
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303


def test_administration_requires_csrf_and_org_role(case):
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    assert case.login("guest").status_code == 303
    with case.app.state.transaction() as tx:
        project_id = tx.execute("SELECT id FROM projects").fetchone()["id"]
        agent_id = tx.execute("SELECT id FROM actors WHERE slug = 'coordinator'").fetchone()["id"]
    limit_path = f"/projects/{project_id}/limits"
    fields = {"expected_version": 1, "tool_call_limit": 12, "command_id": str(uuid4())}
    assert case.post("chen", limit_path, **fields).status_code == 403
    assert case.post("guest", limit_path, **fields).status_code == 403
    assert case.post("lin", limit_path, **fields, csrf_token="invalid").status_code == 403
    assert case.post("lin", limit_path, **fields).status_code == 303
    assert case.post("lin", limit_path, **fields).status_code == 303
    assert case.post("lin", limit_path, **(fields | {"tool_call_limit": 11})).status_code == 409
    assert case.post("lin", limit_path, **(fields | {"command_id": str(uuid4())})).status_code == 409

    disable_path = f"/agents/{agent_id}/disable"
    disable = {"expected_version": 1, "command_id": str(uuid4())}
    assert case.post("chen", disable_path, **disable).status_code == 403
    assert case.post("lin", disable_path, **disable).status_code == 303
    assert case.post("lin", disable_path, **disable).status_code == 303
    with case.app.state.transaction() as tx:
        project = tx.execute(
            "SELECT tool_call_limit, version FROM projects WHERE id = %s", (project_id,)
        ).fetchone()
        # Both the limit change and the disabled executor invalidate project forms.
        assert project == {"tool_call_limit": 12, "version": 3}
        assert not tx.execute("SELECT 1 FROM project_members WHERE actor_id = %s", (agent_id,)).fetchone()
        agent = tx.execute("SELECT enabled, version FROM actors WHERE id = %s", (agent_id,)).fetchone()
        assert agent == {"enabled": False, "version": 2}
        assert tx.execute("SELECT count(*) AS count FROM identity_commands").fetchone()["count"] == 2


def test_admin_audit_preserves_authorization_after_revocation(case):
    assert case.login("lin").status_code == 303
    with case.app.state.transaction() as tx:
        project = tx.execute("SELECT id, org_id FROM projects").fetchone()
    path = f"/projects/{project['id']}/limits"
    command_id = uuid4()
    fields = {"expected_version": 1, "tool_call_limit": 12, "command_id": str(command_id)}
    assert case.post("lin", path, **fields).status_code == 303

    with case.app.state.transaction() as tx:
        actor = tx.execute(
            """
            UPDATE org_memberships SET role = 'member', version = version + 1
            WHERE account_id = (SELECT id FROM accounts WHERE login_key = 'lin')
              AND org_id = %s RETURNING actor_id AS id
            """,
            (project["org_id"],),
        ).fetchone()
    assert case.post("lin", path, **fields).status_code == 403

    with case.app.state.transaction() as tx:
        audit = tx.execute(
            """
            SELECT actor_id, org_id, authorization_role, authorization_actor_version,
                   authorization_membership_version, result_version
            FROM identity_commands WHERE command_id = %s
            """,
            (command_id,),
        ).fetchone()
        assert audit == {
            "actor_id": actor["id"],
            "org_id": project["org_id"],
            "authorization_role": "owner",
            "authorization_actor_version": 1,
            "authorization_membership_version": 1,
            "result_version": 2,
        }


def test_account_sessions_resolve_only_live_memberships(fresh_dsn):
    from worklore.db import transaction
    from worklore.identity import session
    from worklore.identity.accounts import (
        add_member,
        authenticate,
        create_account,
        resolve_member,
    )

    password = token_urlsafe(20)
    with transaction(fresh_dsn) as tx:
        account = create_account(tx, " Ｓtraße ", "林悦", password)
        assert authenticate(tx, "STRASSE", password) == account
        assert authenticate(tx, "STRASSE", password + "!") is None
        with pytest.raises(HTTPException) as duplicate:
            create_account(tx, "strasse", "其他人", password)
        assert duplicate.value.status_code == 409
        token = session.open_session(tx, "strasse", password, None)
        initial = session.find_account_session(tx, token)
        assert initial.account_id == account and initial.actor is None
        assert session.find_session(tx, token) is None
        org = tx.execute("INSERT INTO organizations (slug, name) VALUES ('team', '原组') RETURNING id").fetchone()["id"]
        membership = add_member(tx, account, org, "member")
        assert add_member(tx, account, org, "admin") == membership
        actor = resolve_member(tx, account, org)
        selected = session.open_session(tx, "strasse", password, token)
        assert session.find_account_session(tx, token) is None
        current = session.find_session(tx, selected)
        assert current.actor == actor and current.role == "member"
        assert session.find_session_by_id(tx, current.session_id) == current
        second = tx.execute("INSERT INTO organizations (slug, name) VALUES ('new', '新组') RETURNING id").fetchone()["id"]
        add_member(tx, account, second, "owner")
        multi = session.open_session(tx, "strasse", password, None)
        assert session.find_account_session(tx, multi).actor is None
        assert session.find_session(tx, selected).actor == actor
        tx.execute("UPDATE org_memberships SET status = 'suspended' WHERE id = %s", (membership,))
        with pytest.raises(HTTPException):
            resolve_member(tx, account, org)
        with pytest.raises(HTTPException):
            add_member(tx, account, org, "member")
        assert session.find_session(tx, selected) is None
        assert session.find_account_session(tx, selected).actor is None
        tx.execute("UPDATE org_memberships SET status = 'removed' WHERE id = %s", (membership,))
        assert add_member(tx, account, org, "member") != membership
        assert resolve_member(tx, account, org).id != actor.id
        assert session.find_session(tx, selected) is None
        tx.execute("UPDATE accounts SET enabled = false WHERE id = %s", (account,))
        assert session.find_account_session(tx, multi) is None
        assert authenticate(tx, "STRASSE", password) is None


def test_stale_context_precedes_csrf(fresh_dsn):
    from worklore.db import transaction
    from worklore.identity.accounts import create_account
    from worklore.identity.session import check_write, open_session

    with transaction(fresh_dsn) as tx:
        password = token_urlsafe(24)
        create_account(tx, "person", "新成员", password)
        token = open_session(tx, "person", password, None)
        request = Request({"type": "http", "headers": [(b"cookie", f"worklore_session={token}".encode())]})
        request.state.context_version = 99
        with pytest.raises(HTTPException) as stale:
            check_write(tx, request, "invalid", lock=True)
        assert stale.value.status_code == 409


def test_seed_refuses_to_take_over_real_accounts_or_organizations(fresh_dsn):
    from worklore.db import transaction
    from worklore.identity.accounts import authenticate, create_account
    from worklore.identity.pilot import seed_pilot

    with transaction(fresh_dsn) as tx:
        password = token_urlsafe(24)
        existing = create_account(tx, "Ｃhen", "真实账号", password)
        with pytest.raises(ValueError):
            seed_pilot(tx, token_urlsafe(24), token_urlsafe(24))
        assert tx.execute("SELECT id FROM organizations").fetchone() is None
        assert tx.execute("SELECT id FROM accounts").fetchall() == [{"id": existing}]
        assert authenticate(tx, "chen", password) == existing
        tx.execute("INSERT INTO organizations (slug, name) VALUES ('pilot', '真实团队')")
        assert not seed_pilot(tx, token_urlsafe(24), token_urlsafe(24))
        assert tx.execute("SELECT name FROM organizations").fetchall() == [{"name": "真实团队"}]
        assert tx.execute("SELECT id FROM org_memberships").fetchone() is None


def test_seed_keeps_the_callers_transaction(fresh_dsn):
    from worklore.db import transaction
    from worklore.identity.pilot import seed_pilot

    with transaction(fresh_dsn) as tx:
        assert seed_pilot(tx, token_urlsafe(24), token_urlsafe(24))
        tx.rollback()
        assert tx.execute("SELECT id FROM organizations").fetchone() is None
        assert tx.execute("SELECT id FROM accounts").fetchone() is None


def test_cached_admin_grant_cannot_outlive_membership(fresh_dsn):
    from worklore.db import transaction
    from worklore.identity.admin import apply_admin_command
    from worklore.identity.pilot import seed_pilot
    from worklore.identity.session import find_session, open_session

    password = token_urlsafe(24)
    with transaction(fresh_dsn) as tx:
        seed_pilot(tx, token_urlsafe(24), password)
        tx.execute("UPDATE org_memberships SET role = 'admin', version = 2 WHERE role = 'member'")
        session = find_session(tx, open_session(tx, "chen", password, None))
        project = tx.execute("SELECT id FROM projects").fetchone()["id"]
        command = {"target_id": project, "expected_version": 1, "tool_call_limit": 10, "command_id": uuid4()}
        apply_admin_command(tx, session, **command)
        assert tx.execute(
            "SELECT authorization_role, authorization_membership_version FROM identity_commands"
        ).fetchone() == {"authorization_role": "admin", "authorization_membership_version": 2}
    with transaction(fresh_dsn) as tx:
        tx.execute("UPDATE org_memberships SET role = 'member', version = 3 WHERE role = 'admin'")
        with pytest.raises(HTTPException) as denied:
            apply_admin_command(tx, session, **command)
        assert denied.value.status_code == 403
