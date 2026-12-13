import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient


def identity(page):
    assert page.status_code == 200
    return {
        "csrf_token": re.search(r'name="csrf-token" content="([^"]+)"', page.text)[1],
        "context_version": int(re.search(r'data-context-version="(\d+)"', page.text)[1]),
    }


def selected(page):
    return re.search(r'data-org-id="([^"]*)"', page.text)[1]


def post(client, url, fields, **payload):
    return client.post(url, data=fields | payload, follow_redirects=False)


def create(client, name, **fields):
    page = client.get("/organizations")
    assert page.status_code == 200
    response = post(client, "/organizations", identity(page), name=name, command_id=str(uuid4()), **fields)
    assert response.status_code == 303
    return selected(client.get("/inbox"))


def test_empty_single_many(case):
    # A new account must have a useful home even before it has a human actor.
    from worklore.identity.accounts import create_account

    with case.app.state.transaction() as tx:
        account = create_account(tx, "min", "明", "independent-passphrase")

    def login():
        browser = TestClient(case.app)
        response = browser.post("/session", data={
            "username": "min", "password": "independent-passphrase", "csrf_token": case.csrf(browser.get("/")),
        })
        assert response.status_code == 200
        return browser, response

    client, empty = login()
    assert empty.url.path == "/organizations" and selected(empty) == ""
    assert "试点团队" not in empty.text and "产品研发试点" not in empty.text
    assert client.get("/private").url.path == "/organizations"
    first = create(client, " 同名工作组 ", account_id=str(uuid4()), role="member")
    assert UUID(first)
    with case.app.state.transaction() as tx:
        member = tx.execute(
            """SELECT m.account_id, m.role, m.status, a.kind, o.name FROM org_memberships m
               JOIN actors a ON a.id=m.actor_id JOIN organizations o ON o.id=m.org_id
               WHERE m.org_id=%s""", (first,),
        ).fetchall()
        assert member == [{"account_id": account, "role": "owner", "status": "active",
                           "kind": "human", "name": "同名工作组"}]
        assert tx.execute(
            "SELECT kind FROM actors WHERE org_id=%s ORDER BY kind", (first,)
        ).fetchall() == [{"kind": "human"}, {"kind": "personal"}]
    second_client, single = login()
    assert single.url.path == "/inbox" and selected(single) == first
    second = create(second_client, "同名工作组")
    assert first != second
    chooser, many = login()
    assert many.url.path == "/organizations" and selected(many) == ""
    assert first in many.text and second in many.text
    assert post(chooser, "/session/organization", identity(many), org_id=first).status_code == 303
    assert selected(chooser.get("/")) == first


def test_stale_tab_cannot_cross_write(case):
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    original = client.get("/private")
    old = identity(original)
    with case.app.state.transaction() as tx:
        project_id = tx.execute("SELECT id FROM projects").fetchone()["id"]
    second = create(client, "研发二组")
    current = identity(client.get("/"))
    assert current["context_version"] == old["context_version"] + 1
    assert current["csrf_token"] != old["csrf_token"]
    assert selected(original) != second
    draft = {"command_id": str(uuid4()), "expected_version": 1, "goal": "不要写入新组织"}
    assert post(client, "/drafts", old, **draft).status_code == 409
    assert post(client, "/drafts", old, **(draft | {"goal": " "})).status_code == 409
    assert post(client, "/drafts", current, **(draft | {"goal": " "})).status_code == 422
    profile = {"command_id": str(uuid4()), "expected_version": 1, "display_name": " "}
    assert post(client, "/account/profile", old, **profile).status_code == 409
    assert post(client, "/account/profile", current, **profile).status_code == 422
    assert post(client, "/drafts", current, csrf_token="invalid", **draft).status_code == 403
    assert post(client, "/session/organization", old, org_id=selected(original)).status_code == 409
    assert post(client, "/organizations", old, name="失效请求", command_id=str(uuid4())).status_code == 409
    assert post(client, "/session/organization", current, org_id=str(uuid4())).status_code == 404
    assert post(client, "/session/organization", current, org_id=second, csrf_token="invalid").status_code == 403
    assert selected(client.get("/")) == second
    project = client.get(f"/projects/{project_id}")
    assert project.status_code == 404 and "产品研发试点" not in project.text
    with case.app.state.transaction() as tx:
        assert not tx.execute("SELECT 1 FROM private_drafts").fetchone()
        assert not tx.execute("SELECT 1 FROM organizations WHERE name='失效请求'").fetchone()


def test_org_command_requires_explicit_context(case):
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    fields = identity(client.get("/private"))
    del fields["context_version"]
    draft = {"command_id": str(uuid4()), "expected_version": 1, "goal": "缺少组织版本"}
    assert post(client, "/drafts", fields, **draft).status_code == 422
    with case.app.state.transaction() as tx:
        assert not tx.execute("SELECT 1 FROM private_drafts").fetchone()


def test_devices_switch_independently(case):
    assert case.login("chen").status_code == 303
    one = case.clients["chen"]
    assert case.login("chen").status_code == 303
    two = case.clients["chen"]
    before = two.get("/")
    first = selected(before)
    initial = identity(before)
    other = create(one, "独立空间")
    assert selected(two.get("/")) == first
    assert identity(two.get("/")) == initial
    assert "产品研发试点" in two.get("/").text and "产品研发试点" not in one.get("/").text
    assert 'href="/invitations"' not in two.get("/").text
    draft = post(two, "/drafts", initial, command_id=str(uuid4()), expected_version=1, goal="只为甲组保存")
    assert draft.status_code == 303
    assert "只为甲组保存" in two.get("/private").text
    assert "只为甲组保存" not in one.get("/private").text
    assert one.get(draft.headers["location"]).status_code == 404
    assert post(one, "/session/organization", identity(one.get("/")), org_id=first).status_code == 303
    assert "只为甲组保存" in one.get("/private").text
    assert post(two, "/session/organization", initial, org_id=other).status_code == 303
    assert selected(one.get("/")) == first and selected(two.get("/")) == other


def test_creating_twice_is_one_command(case):
    from worklore.organizations.workspaces import create_org

    command = uuid4()
    with case.app.state.transaction() as tx:
        account = tx.execute("SELECT id FROM accounts WHERE login='chen'").fetchone()["id"]

    def run(name):
        with case.app.state.transaction() as tx:
            return create_org(tx, account, name, command)

    with ThreadPoolExecutor(max_workers=2) as workers:
        ids = list(workers.map(run, ["研究组", "研究组"]))
    assert ids[0] == ids[1]
    with pytest.raises(HTTPException) as conflict:
        run("另一个组织")
    assert conflict.value.status_code == 409
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT count(*) AS n FROM organizations WHERE name='研究组'").fetchone()["n"] == 1


def test_creation_leaves_no_org_if_owner_is_ineligible(case):
    from worklore.organizations.workspaces import create_org

    with case.app.state.transaction() as tx:
        with pytest.raises(HTTPException) as denied:
            create_org(tx, uuid4(), "不能没有所有者", uuid4())
        assert denied.value.status_code == 404
        assert not tx.execute("SELECT 1 FROM organizations WHERE name='不能没有所有者'").fetchone()


def test_concurrent_switch_cannot_consume_the_same_context_twice(case):
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    first = selected(client.get("/"))
    second = create(client, "第二组")
    create(client, "第三组")
    cookies = dict(client.cookies)
    token = identity(client.get("/"))
    start = Barrier(2, timeout=10)

    def switch(org):
        tab = TestClient(case.app, cookies=cookies)
        start.wait()
        return post(tab, "/session/organization", token, org_id=org).status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(switch, [first, second]))
    assert sorted(results) == [303, 409]
    page = client.get("/")
    assert selected(page) == (first if results[0] == 303 else second)
    assert identity(page)["context_version"] == token["context_version"] + 1


def test_switch_checks_membership_and_context_under_lock(case):
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    original = selected(client.get("/"))
    create(client, "新组织")
    token = identity(client.get("/"))
    with case.app.state.transaction() as tx:
        tx.execute("UPDATE org_memberships SET status='suspended' WHERE org_id=%s", (original,))
    assert post(client, "/session/organization", token, org_id=original).status_code == 404
    assert identity(client.get("/")) == token
    assert "试点团队" not in client.get("/organizations").text
    for value in ("", " ", "a" * 121, "a\x00b"):
        assert post(client, "/organizations", token, name=value, command_id=str(uuid4())).status_code == 422
