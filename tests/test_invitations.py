import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from worklore.db import transaction
from worklore.identity.accounts import Actor, add_member, create_account
from worklore.organizations.invitations import (
    accept_invite,
    issue_invite,
    revoke_invite,
)


def form_fields(page, action):
    assert page.status_code == 200
    form = page.text.split(f'action="{action}"', 1)[1].split("</form>", 1)[0]
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]+)"', form))
    assert {"command_id", "csrf_token", "context_version"} <= fields.keys()
    return fields


def issued_token(response):
    assert response.status_code == 200
    return re.search(r'id="invite-token"[^>]*value="([^"]+)"', response.text)[1]


def test_invite_once(case, caplog):
    assert case.login("lin").status_code == 303
    owner = case.clients["lin"]
    page = owner.get("/invitations")
    fields = form_fields(page, "/invitations")
    assert fields.get("expected_version") == "1"
    issued = owner.post("/invitations", data=fields)
    assert issued.status_code == 200
    assert issued.headers["cache-control"] == "no-store"
    token = issued_token(issued)
    assert issued.text.count(token) == 1
    assert token not in str(issued.url) and token not in str(issued.headers)
    assert token not in owner.get("/invitations").text
    replay = owner.post("/invitations", data=fields)
    assert replay.status_code == 200
    assert 'id="invite-token"' not in replay.text and token not in replay.text
    assert owner.post("/invitations", data=fields | {"expected_version": 2}).status_code == 409
    assert owner.post("/invitations", data=fields | {"target_login": "chen"}).status_code == 409
    with case.app.state.transaction() as tx:
        [row] = tx.execute("SELECT * FROM invitations").fetchall()
        assert row["token_hash"] == sha256(token.encode()).digest()
        assert row["expires_at"] - row["created_at"] == timedelta(hours=48)
        assert token not in str(row)
        [receipt] = tx.execute("SELECT * FROM command_receipts").fetchall()
        assert receipt["result_id"] == row["id"] and token not in str(receipt)
    # A retried request should identify the right invitation even if several
    # untargeted codes were issued in the same minute.
    reference = row["id"].hex[:8]
    assert issued.text.count(f"#{reference}") == 2
    assert replay.text.count(f"#{reference}") == 2
    assert f"#{reference}" in owner.get("/invitations").text
    assert token not in caplog.text


def test_issue_invite_requires_initial_version(case):
    assert case.login("lin").status_code == 303
    owner = case.clients["lin"]
    path = "/invitations"
    fields = form_fields(owner.get(path), path)
    wrong = fields | {"expected_version": 2}
    assert owner.post(path, data=wrong | {"csrf_token": "invalid"}).status_code == 403
    assert owner.post(path, data=wrong).status_code == 409
    fields.pop("expected_version", None)
    assert owner.post(path, data=fields).status_code == 422
    with case.app.state.transaction() as tx:
        assert not tx.execute("SELECT 1 FROM invitations").fetchone()
        assert not tx.execute("SELECT 1 FROM command_receipts").fetchone()


def test_admin_and_member_http(case):
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    owner = case.clients["lin"]
    member = case.clients["chen"]
    assert member.get("/invitations").status_code == 404
    unauthorized = form_fields(member.get("/invitations/accept"), "/invitations/accept")
    for version in (1, 2):
        assert member.post("/invitations", data=unauthorized | {"expected_version": version}).status_code == 403
    issue = form_fields(owner.get("/invitations"), "/invitations")
    assert owner.post("/invitations", data=issue | {"csrf_token": "x"}).status_code == 403
    missing = owner.post(
        "/invitations", data=issue | {"target_login": "missing"}, headers={"Accept": "text/html"}
    )
    assert missing.status_code == 404 and 'name="target_login"' in missing.text
    issued = owner.post("/invitations", data=issue)
    with case.app.state.transaction() as tx:
        [invite] = tx.execute("SELECT id FROM invitations").fetchall()
    path = f"/invitations/{invite['id']}/revoke"
    revoke = form_fields(issued, path)
    assert member.post(path, data=unauthorized | {"expected_version": 1}).status_code == 403
    for _ in range(2):
        result = owner.post(path, data=revoke, follow_redirects=False)
        assert result.status_code == 303 and result.headers["location"] == "/invitations"
    assert "已撤回" in owner.get("/invitations").text
    code = issued_token(issued)
    denied = member.post(
        "/invitations/accept", data=unauthorized | {"token": code}, headers={"Accept": "text/html"}
    )
    assert denied.status_code == 404 and code not in denied.text
    assert 'name="token"' in denied.text and 'role="alert"' in denied.text


def test_targeted_http_join_no_org(case, caplog):
    with case.app.state.transaction() as tx:
        user = create_account(tx, "newcomer", "新成员", case.passwords["guest"])
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    owner = case.clients["lin"]
    issue = form_fields(owner.get("/invitations"), "/invitations")
    issued = owner.post("/invitations", data=issue | {"target_login": " ＮＥＷCOMER ", "role": "admin"})
    code = issued_token(issued)
    path = "/invitations/accept"
    member = case.clients["chen"]
    wrong = member.post(path, data=form_fields(member.get(path), path) | {"token": code})
    assert wrong.status_code == 404 and code not in wrong.text
    newcomer = TestClient(case.app)
    assert newcomer.get(path, follow_redirects=False).status_code == 303
    login = {"username": "newcomer", "password": case.passwords["guest"], "csrf_token": case.csrf(newcomer.get("/"))}
    assert newcomer.post("/session", data=login, follow_redirects=False).status_code == 303
    fields = form_fields(newcomer.get(path), path) | {"token": code, "role": "owner"}
    assert newcomer.post(path, data=fields | {"csrf_token": ""}).status_code == 403
    accepted = newcomer.post(path, data=fields, follow_redirects=False)
    assert accepted.status_code == 303 and accepted.headers["location"] == "/inbox"
    assert newcomer.post(path, data=fields).status_code == 409
    inbox = newcomer.get("/inbox")
    assert "试点团队" in inbox.text and "产品研发试点" not in inbox.text
    assert "已领取" in owner.get("/invitations").text
    with case.app.state.transaction() as tx:
        [member] = tx.execute("SELECT * FROM org_memberships WHERE account_id = %s", (user,)).fetchall()
        assert member["role"] == "member"
        [receipt] = tx.execute("SELECT * FROM workspace_commands WHERE action = 'accept_invite'").fetchall()
        assert receipt["result_id"] == member["id"] and code not in str(receipt)
        project = tx.execute("SELECT id FROM projects").fetchone()["id"]
    assert newcomer.get(f"/projects/{project}").status_code == 404
    assert code not in caplog.text


def account(tx, login):
    return tx.execute(
        "SELECT id FROM accounts WHERE login_key = %s", (login,)
    ).fetchone()["id"]


def actor(tx, login, slug="pilot"):
    row = tx.execute(
        """SELECT m.actor_id, m.org_id FROM org_memberships m
           JOIN accounts a ON a.id = m.account_id JOIN organizations o ON o.id = m.org_id
           WHERE o.slug = %s AND a.login_key = %s AND m.status = 'active'""",
        (slug, login),
    ).fetchone()
    return Actor(row["actor_id"], row["org_id"], "human", None)


@pytest.fixture
def team(case):
    with case.app.state.transaction() as tx:
        org = tx.execute(
            "INSERT INTO organizations (slug, name) VALUES ('second', '第二团队') RETURNING id"
        ).fetchone()["id"]
        add_member(tx, account(tx, "lin"), org, "owner")
        tx.execute(
            "INSERT INTO projects (org_id, name, slug) VALUES (%s, '受限项目', 'limited')",
            (org,),
        )
        return actor(tx, "lin", "second")


def race(case, *operations):
    ready = Barrier(len(operations), timeout=5)

    def run(operation):
        try:
            with case.app.state.transaction() as tx:
                ready.wait()
                return operation(tx)
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        return list(pool.map(run, operations))


def test_concurrent_invite_claim(case, team):
    with case.app.state.transaction() as tx:
        code = issue_invite(tx, team).token
        first, second = account(tx, "chen"), account(tx, "guest")

    results = race(
        case,
        lambda tx: accept_invite(tx, first, code),
        lambda tx: accept_invite(tx, second, code),
    )
    assert results.count(404) == 1
    with case.app.state.transaction() as tx:
        rows = tx.execute(
            """SELECT * FROM org_memberships WHERE org_id = %s AND actor_id <> %s
               AND status = 'active'""",
            (team.org_id, team.id),
        ).fetchall()
        new_active_members = len(rows)
        assert new_active_members == 1
        [member] = rows
        assert member["id"] in results and member["role"] == "member"
        assert actor(tx, "chen" if member["account_id"] == first else "guest").id != member["actor_id"]
        project_access = tx.execute(
            "SELECT * FROM project_members WHERE actor_id = %s", (member["actor_id"],)
        ).fetchall()
        assert project_access == []


def test_concurrent_revoke_or_accept(case, team):
    with case.app.state.transaction() as tx:
        invite = issue_invite(tx, team)
        user = account(tx, "chen")

    accepted, revoked = race(
        case,
        lambda tx: accept_invite(tx, user, invite.token),
        lambda tx: revoke_invite(tx, team, invite.id),
    )
    with case.app.state.transaction() as tx:
        [row] = tx.execute("SELECT * FROM invitations").fetchall()
        members = tx.execute(
            "SELECT id FROM org_memberships WHERE org_id = %s AND account_id = %s",
            (team.org_id, user),
        ).fetchall()
        if row["revoked_at"]:
            assert accepted == 404 and revoked is None and members == []
            assert row["accepted_at"] is None
        else:
            assert revoked == 409 and members == [{"id": accepted}]
            assert row["accepted_membership_id"] == accepted


def test_invite_wrong_account_expired_revoked(case, team):
    with case.app.state.transaction() as tx:
        user = account(tx, "chen")
        targeted = issue_invite(tx, team, account(tx, "guest"))
        revoked = issue_invite(tx, team)
        revoke_invite(tx, team, revoked.id)
        expired = issue_invite(tx, team)
        tx.execute(
            """UPDATE invitations SET created_at = clock_timestamp() - interval '2 days',
               expires_at = clock_timestamp() - interval '1 hour' WHERE id = %s""",
            (expired.id,),
        )
        for code in (targeted.token, revoked.token, expired.token, "", "无效"):
            with pytest.raises(HTTPException) as denied:
                accept_invite(tx, user, code)
            assert denied.value.status_code == 404
        assert tx.execute("SELECT id FROM invitations WHERE accepted_at IS NOT NULL").fetchall() == []
        assert tx.execute(
            "SELECT kind, owner_id FROM actors WHERE org_id = %s ORDER BY kind", (team.org_id,),
        ).fetchall() == [{"kind": "human", "owner_id": None}, {"kind": "personal", "owner_id": team.id}]
        assert accept_invite(tx, account(tx, "guest"), targeted.token)


def test_expiry_at_server_clock(case, team):
    with case.app.state.transaction() as tx:
        user = account(tx, "chen")
        invite = issue_invite(tx, team, user)
        # The transaction started before expiry. now() would still accept this code.
        deadline = tx.execute(
            "UPDATE invitations SET expires_at = clock_timestamp() WHERE id = %s RETURNING expires_at",
            (invite.id,),
        ).fetchone()["expires_at"]
        with pytest.raises(HTTPException):
            accept_invite(tx, user, invite.token)
        with pytest.raises(HTTPException):
            revoke_invite(tx, team, invite.id)
        with pytest.raises(HTTPException):
            issue_invite(tx, team, user, deadline)
        [row] = tx.execute("SELECT * FROM invitations").fetchall()
        assert not row["accepted_at"] and not row["revoked_at"]
        assert tx.execute(
            "SELECT id FROM org_memberships WHERE org_id = %s AND account_id = %s",
            (team.org_id, user),
        ).fetchall() == []


def test_expiry_while_waiting_for_member_lock(case, team, monkeypatch):
    with case.app.state.transaction() as tx:
        user = account(tx, "chen")
        invite = issue_invite(tx, team)

    with case.app.state.transaction() as claimant, ThreadPoolExecutor(max_workers=1) as pool:
        claimant_pid = claimant.info.backend_pid
        with case.app.state.transaction() as lock:
            lock.execute("SELECT id FROM accounts WHERE id = %s FOR UPDATE", (user,))
            result = pool.submit(accept_invite, claimant, user, invite.token)
            timeout = monotonic() + 5
            while not lock.execute(
                "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s)) AS waiting", (claimant_pid,),
            ).fetchone()["waiting"]:
                if result.done():
                    result.result()
                    pytest.fail("Claim did not wait for the account")
                assert monotonic() < timeout, "Claimant did not reach the account lock"
                sleep(0.01)

            # The initial expiry check passed. Hit the exact deadline at the recheck.
            monkeypatch.setattr("worklore.organizations.invitations._now", lambda tx: invite.expires_at)
        # Catch inside the transaction to detect a partially committed join.
        with pytest.raises(HTTPException) as denied:
            result.result(timeout=5)
        assert denied.value.status_code == 404
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT accepted_at FROM invitations").fetchone()["accepted_at"] is None
        assert not tx.execute(
            "SELECT id FROM org_memberships WHERE org_id = %s AND account_id = %s", (team.org_id, user),
        ).fetchone()
        assert tx.execute(
            "SELECT kind, owner_id FROM actors WHERE org_id = %s ORDER BY kind", (team.org_id,),
        ).fetchall() == [{"kind": "human", "owner_id": None}, {"kind": "personal", "owner_id": team.id}]


def test_replay_http_cannot_select_replacement_membership(case, team):
    with case.app.state.transaction() as tx:
        code = issue_invite(tx, team).token
        original = actor(tx, "chen").org_id
    assert case.login("chen").status_code == 303
    client = case.clients["chen"]
    path = "/invitations/accept"
    first = form_fields(client.get(path), path) | {"token": code}
    joined = client.post(path, data=first)
    assert f'data-org-id="{team.org_id}"' in joined.text
    switch = form_fields(client.get(path), path) | {"org_id": str(original)}
    assert client.post("/session/organization", data=switch, follow_redirects=False).status_code == 303
    with case.app.state.transaction() as tx:
        user = account(tx, "chen")
        tx.execute(
            """UPDATE org_memberships SET status = 'removed', version = version + 1
               WHERE account_id = %s AND org_id = %s""",
            (user, team.org_id),
        )
        accept_invite(tx, user, issue_invite(tx, team).token)
    repeat = form_fields(client.get(path), path) | {"token": code}
    for command in (first["command_id"], repeat["command_id"]):
        assert client.post(path, data=repeat | {"command_id": command}).status_code == 409
        assert f'data-org-id="{original}"' in client.get("/inbox").text


def test_member_retry(case, team):
    with case.app.state.transaction() as tx:
        user = account(tx, "chen")
        first = issue_invite(tx, team, user)
        duplicate = issue_invite(tx, team)

    accepted_id, duplicate_id = race(
        case,
        lambda tx: accept_invite(tx, user, first.token),
        lambda tx: accept_invite(tx, user, duplicate.token),
    )
    with case.app.state.transaction() as tx:
        assert duplicate_id == accepted_id
        [member] = tx.execute(
            "SELECT * FROM org_memberships WHERE org_id = %s AND account_id = %s",
            (team.org_id, user),
        ).fetchall()
        assert member["id"] == accepted_id and member["role"] == "member"
        tx.execute(
            "UPDATE org_memberships SET status = 'removed', version = version + 1 WHERE id = %s",
            (accepted_id,),
        )
        replayed_id = accept_invite(tx, user, first.token)
        assert replayed_id == accepted_id
        assert tx.execute(
            "SELECT status FROM org_memberships WHERE org_id = %s AND account_id = %s",
            (team.org_id, user),
        ).fetchall() == [{"status": "removed"}]
        replacement = accept_invite(tx, user, issue_invite(tx, team).token)
        assert replacement != accepted_id
        assert accept_invite(tx, user, first.token) == accepted_id
        assert actor(tx, "chen", "second").id != member["actor_id"]


def test_invite_permissions_scoped_to_current_org(case, team):
    with case.app.state.transaction() as tx:
        member = actor(tx, "chen")
        with pytest.raises(HTTPException) as denied:
            issue_invite(tx, member)
        assert denied.value.status_code == 403
        tx.execute("UPDATE org_memberships SET role = 'admin' WHERE actor_id = %s", (member.id,))
        invite = issue_invite(tx, member)
        with pytest.raises(HTTPException) as foreign:
            revoke_invite(tx, team, invite.id)
        assert foreign.value.status_code == 404
        owner_id = accept_invite(tx, account(tx, "lin"), invite.token)
        assert tx.execute(
            "SELECT role FROM org_memberships WHERE id = %s", (owner_id,)
        ).fetchone()["role"] == "owner"
        unused = issue_invite(tx, member)
        tx.execute("UPDATE org_memberships SET status = 'suspended' WHERE actor_id = %s", (member.id,))
        with pytest.raises(HTTPException):
            revoke_invite(tx, member, unused.id)
        with pytest.raises(HTTPException):
            accept_invite(tx, account(tx, "chen"), unused.token)
        revoke_invite(tx, actor(tx, "lin"), unused.id)


def test_invite_membership_cannot_cross_org(fresh_dsn):
    with transaction(fresh_dsn) as tx:
        user = create_account(tx, "owner", "负责人", str(uuid4()))
        tx.execute("INSERT INTO organizations (slug, name) VALUES ('pilot', '甲'), ('other', '乙')")
        for row in tx.execute("SELECT id FROM organizations"):
            add_member(tx, user, row["id"], "owner")
        invite = issue_invite(tx, actor(tx, "owner"), user)
        assert invite.token not in repr(invite)
        other = actor(tx, "owner", "other")
        with pytest.raises(psycopg.errors.ForeignKeyViolation), tx.transaction():
            tx.execute(
                """UPDATE invitations SET accepted_membership_id = m.id,
                       accepted_by_account_id = m.account_id, accepted_at = clock_timestamp()
                   FROM org_memberships m WHERE m.actor_id = %s AND invitations.id = %s""",
                (other.id, invite.id),
            )
