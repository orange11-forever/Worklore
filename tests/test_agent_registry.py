from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from secrets import token_urlsafe
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from worklore import db
from worklore.agents.registry import (
    AgentConfig,
    assign_agent,
    configure_agent,
    eligible_agents,
    ensure_assistant,
)
from worklore.app import create_app
from worklore.db import transaction
from worklore.identity.accounts import Actor, add_member, create_account, resolve_member
from worklore.identity.admin import apply_admin_command
from worklore.identity.session import SESSION_COOKIE, find_session, open_session
from worklore.projects.access import create_project, require_capability


def _organization(tx, account):
    org_id = tx.execute(
        "INSERT INTO organizations (slug, name) VALUES (%s, '同名团队') RETURNING id", (uuid4().hex,),
    ).fetchone()["id"]
    add_member(tx, account, org_id, "owner")
    return resolve_member(tx, account, org_id)


def _assistants(tx, owner):
    return [row["id"] for row in tx.execute(
        "SELECT id FROM actors WHERE org_id = %s AND owner_id = %s AND kind = 'personal' AND enabled",
        (owner.org_id, owner.id),
    )]


def test_assistant_per_membership(fresh_dsn):
    with transaction(fresh_dsn) as tx:
        account = create_account(tx, "new", "许川", token_urlsafe(20))
        a = _organization(tx, account)
        b = _organization(tx, account)
        assert len(_assistants(tx, a)) == len(_assistants(tx, b)) == 1

        assistant_in_a = ensure_assistant(tx, a)
        assistant_in_b = ensure_assistant(tx, b)
        assert assistant_in_a != assistant_in_b
        assert _assistants(tx, a) == [assistant_in_a]
        assert _assistants(tx, b) == [assistant_in_b]


def test_no_configured_executor(case):
    assert case.login("lin").status_code == 303
    with case.app.state.transaction() as tx:
        project = tx.execute("SELECT id FROM projects").fetchone()["id"]
        tx.execute("DELETE FROM project_members WHERE actor_id IN (SELECT id FROM actors WHERE kind = 'org_agent')")
    response = case.clients["lin"].get(f"/projects/{project}/agents")
    assert response.status_code == 200
    assert "待配置" in response.text and 'href="/org/agents"' in response.text

    with case.app.state.transaction() as tx:
        missing_candidates = eligible_agents(tx, project, "engineering")
        assert missing_candidates == []


def test_disabled_agent_not_routable(case):
    with case.app.state.transaction() as tx:
        session = find_session(tx, open_session(tx, "lin", case.passwords["lin"], None))
        project = tx.execute("SELECT id FROM projects").fetchone()["id"]
        disabled = Actor(**tx.execute(
            "SELECT id, org_id, kind, owner_id FROM actors WHERE slug = 'engineering'"
        ).fetchone())
        apply_admin_command(tx, session, target_id=disabled.id, expected_version=1, command_id=uuid4())
        assert not tx.execute("SELECT 1 FROM project_members WHERE actor_id = %s", (disabled.id,)).fetchone()

        candidates = eligible_agents(tx, project, "engineering")
        assert disabled not in candidates


def test_upgrade_uses_owner_and_roles_not_slug(test_dsn, monkeypatch):
    schema = "agents_" + uuid4().hex
    with transaction(test_dsn) as tx:
        tx.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    dsn = make_conninfo(test_dsn, options=f"-csearch_path={schema}")
    try:
        with monkeypatch.context() as patch:
            old = [p for p in db._migration_paths() if p.name[:3] <= "008"]
            patch.setattr(db, "_migration_paths", lambda: old)
            db.migrate(dsn)
        with transaction(dsn) as tx:
            password = token_urlsafe(20)
            account = create_account(tx, "previous", "旧成员", password)
            org = tx.execute("INSERT INTO organizations(slug, name) VALUES ('old', '原组') RETURNING id").fetchone()["id"]
            owner = tx.execute(
                """INSERT INTO actors (org_id, kind, slug, display_name) VALUES (%s,'human','old','原成员')
                   RETURNING id""", (org,),
            ).fetchone()["id"]
            tx.execute("INSERT INTO org_memberships(org_id, actor_id, account_id, role) VALUES (%s,%s,%s,'owner')",
                       (org, owner, account))
            # The default by ID deliberately sorts last by display name.
            assistant, other = sorted([uuid4(), uuid4()])
            tx.execute(
                """INSERT INTO actors (id, org_id, kind, slug, display_name, owner_id)
                   VALUES (%s,%s,'personal','unknown','Z 助理',%s),
                          (%s,%s,'personal','additional','A 助理',%s)""",
                (assistant, org, owner, other, org, owner),
            )
            project = tx.execute(
                "INSERT INTO projects(org_id, slug, name) VALUES (%s,'p','历史') RETURNING id", (org,),
            ).fetchone()["id"]
            for slug, enabled in [("testing", True), ("unknown2", False)]:
                agent = tx.execute(
                    """INSERT INTO actors (org_id, kind, slug, display_name, enabled)
                       VALUES (%s,'org_agent',%s,'测试',%s) RETURNING id""", (org, slug, enabled),
                ).fetchone()["id"]
                tx.execute("INSERT INTO project_members(project_id, actor_id, org_id) VALUES (%s,%s,%s)",
                           (project, agent, org))
                tx.execute("INSERT INTO project_role_assignments(project_id, actor_id, org_id, role) "
                           "VALUES (%s,%s,%s,'engineering')", (project, agent, org))
        applied = db.migrate(dsn)
        assert "009_agent_registry.sql" in applied
        with transaction(dsn) as tx:
            member = resolve_member(tx, account, org)
            assert ensure_assistant(tx, member) == assistant
            assert set(_assistants(tx, member)) == {assistant, other}
            assert eligible_agents(tx, project, "testing") == []
            candidates = eligible_agents(tx, project, "engineering")
            assert len(candidates) == 1
            assert tx.execute("SELECT actor_id FROM project_members").fetchall() == [{"actor_id": candidates[0].id}]
            create_project(tx, member, "可委托项目")
            draft = tx.execute(
                """INSERT INTO private_drafts (org_id, owner_id, goal, checks, technical_agreement, private_note)
                   VALUES (%s, %s, '授权检查', '', '', '') RETURNING id""", (org, owner),
            ).fetchone()["id"]
            token = open_session(tx, "previous", password, None)
        with TestClient(create_app(dsn=dsn), cookies={SESSION_COOKIE: token}) as client:
            page = client.get("/private", params={"draft_id": str(draft)})
            assert page.status_code == 200
            select = page.text.split('name="assistant_id"', 1)[1].split("</select>", 1)[0]
            options = [entry.split('"', 1)[0] for entry in select.split('<option value="')[1:]]
            assert options == [str(assistant), str(other)]
    finally:
        with transaction(test_dsn) as tx:
            tx.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_multiple_executors_and_revocation(fresh_dsn):
    with transaction(fresh_dsn) as tx:
        account = create_account(tx, "multiple", "齐同", token_urlsafe(20))
        owner = _organization(tx, account)
        project = create_project(tx, owner, "设备")
        other = create_project(tx, owner, "另一项目")
        config = AgentConfig(owner.org_id, "同名", ("testing", "engineering"), tools=("project_read",))
        first = configure_agent(tx, owner, config)
        assert configure_agent(tx, owner, config) == first
        second = configure_agent(tx, owner, replace(config, command_id=uuid4()))
        assert first != second
        assert eligible_agents(tx, project, "engineering") == []
        assignment = {"expected_version": 1, "expected_agent_version": 1, "command_id": uuid4()}
        for _ in range(2):
            assert assign_agent(tx, owner, project, first, config.capabilities, **assignment) == 2
        assert assign_agent(tx, owner, project, second, ["engineering"], expected_version=2,
                            expected_agent_version=1, command_id=uuid4()) == 3
        candidates = eligible_agents(tx, project, "engineering")
        assert {item.id for item in candidates} == {first, second}
        assert eligible_agents(tx, other, "engineering") == []
        assert eligible_agents(tx, project, "reviewer") == []
        with pytest.raises(HTTPException):
            require_capability(tx, candidates[0], project, "review")

        reduced = replace(config, agent_id=first, capabilities=("testing",), command_id=uuid4())
        configure_agent(tx, owner, reduced)
        configure_agent(tx, owner, replace(config, agent_id=first, expected_version=2, command_id=uuid4()))
        assert [item.id for item in eligible_agents(tx, project, "engineering")] == [second]
        assert [item.id for item in eligible_agents(tx, project, "testing")] == [first]
        configure_agent(tx, owner, replace(config, agent_id=first, expected_version=3,
                                           command_id=uuid4(), enabled=False))
        configure_agent(tx, owner, replace(config, agent_id=first, expected_version=4, command_id=uuid4()))
        assert eligible_agents(tx, project, "testing") == []
        assert not tx.execute("SELECT 1 FROM project_members WHERE actor_id = %s", (first,)).fetchone()
        with pytest.raises(HTTPException) as stale:
            assign_agent(tx, owner, project, first, config.capabilities, **assignment)
        assert stale.value.status_code == 409
        tx.execute("UPDATE projects SET frozen = true WHERE id = %s", (project,))
        assert eligible_agents(tx, project, "engineering") == []


def test_configuration_serializes_conflicting_updates(fresh_dsn):
    with transaction(fresh_dsn) as tx:
        account = create_account(tx, "concurrent", "田新", token_urlsafe(20))
        owner = _organization(tx, account)
        config = AgentConfig(owner.org_id, "初始", ("coordinator",))
        agent_id = configure_agent(tx, owner, config)
    start = Barrier(2)

    def update(name):
        with transaction(fresh_dsn) as tx:
            start.wait(timeout=10)
            try:
                configure_agent(tx, owner, replace(config, display_name=name, agent_id=agent_id, command_id=uuid4()))
            except HTTPException as exc:
                return exc.status_code
            return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(update, ["一号", "二号"])) == [200, 409]
    with transaction(fresh_dsn) as tx:
        assert tx.execute("SELECT version FROM actors WHERE id = %s", (agent_id,)).fetchone()["version"] == 2


def _form(**changes):
    return {
        "command_id": str(uuid4()), "expected_version": 1, "display_name": "协调伙伴",
        "model_alias": "fast", "tools": ["project_read", "propose_change"],
        "capabilities": ["coordinator", "engineering"], "enabled": "true",
    } | changes


def test_manager_configuration_and_assignment(case):
    for username in ("lin", "chen", "guest"):
        assert case.login(username).status_code == 303
    create = _form()
    assert case.post("chen", "/org/agents", **create).status_code == 403
    assert case.post("lin", "/org/agents", **create, csrf_token="bad").status_code == 403
    assert case.post("lin", "/org/agents", **create, context_version=0).status_code == 409
    for _ in range(2):
        assert case.post("lin", "/org/agents", **create).status_code == 303
    assert case.post("lin", "/org/agents", **(create | {"tools": []})).status_code == 409
    with case.app.state.transaction() as tx:
        agent, = tx.execute("SELECT id FROM actors WHERE display_name = '协调伙伴'").fetchall()
        project = tx.execute("SELECT id FROM projects").fetchone()["id"]
    agent_id = str(agent["id"])
    path = f"/projects/{project}/agents"
    fields = {"agent_id": agent_id, "expected_version": 1, "expected_agent_version": 1,
                  "capabilities": ["engineering"], "command_id": str(uuid4())}
    for username, status in [("chen", 403), ("guest", 404)]:
        assert case.clients[username].get(path).status_code == status
        assert case.post(username, path, **fields).status_code == status
    assert case.post("lin", path, **(fields | {"capabilities": ["testing"]})).status_code == 403
    assert case.post("lin", path, **(fields | {"capabilities": ["reviewer"]})).status_code == 422
    assert case.post("lin", path, **fields).status_code == 303
    assert case.post("lin", path, **(fields | {"command_id": str(uuid4())})).status_code == 409
    assert case.post("lin", path, **(fields | {
        "capabilities": [], "expected_version": 2, "command_id": str(uuid4()),
    })).status_code == 303
    assert case.post("lin", f"/org/agents/{agent_id}", **_form(display_name="协作伙伴")).status_code == 303
    stale = fields | {"expected_version": 3, "command_id": str(uuid4())}
    assert case.post("lin", path, **stale).status_code == 409
    org_page = case.clients["lin"].get("/org/agents").text
    assert "协作伙伴" in org_page and "协调伙伴" not in org_page and "陈舟的助理" not in org_page
    assert "协作伙伴" in case.clients["lin"].get(path).text


def test_invalid_config_does_not_store_or_echo_user_secrets(case):
    assert case.login("lin").status_code == 303
    canary = "sk-test-" + token_urlsafe(18)
    for invalid in ({"model_alias": canary}, {"display_name": canary}, {"tools": ["external_write"]},
                    {"capabilities": ["owner"]}, {"capabilities": []}, {"api_key": canary}):
        res = case.post("lin", "/org/agents", **_form(**invalid))
        assert res.status_code == 422
        assert canary not in res.text
    assert canary not in case.clients["lin"].get("/org/agents").text
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT count(*) AS n FROM agent_configs").fetchone()["n"] == 3


def test_agents_are_scoped_to_their_org_and_have_no_login(case):
    assert case.login("lin").status_code == 303
    with case.app.state.transaction() as tx:
        account = create_account(tx, "another", "同名", token_urlsafe(20))
        other = _organization(tx, account)
        foreign = configure_agent(tx, other, AgentConfig(other.org_id, "研发智能体", ("engineering",)))
        project = tx.execute("SELECT id FROM projects").fetchone()["id"]
        for agent in tx.execute("SELECT slug FROM actors WHERE kind IN ('personal', 'org_agent')"):
            assert open_session(tx, agent["slug"], case.passwords["lin"], None) is None
    path = f"/projects/{project}/agents"
    for page in (path, "/org/agents"):
        assert str(foreign) not in case.clients["lin"].get(page).text
    assert case.post("lin", f"/org/agents/{foreign}", **_form()).status_code == 404
    assert case.post(
        "lin", path, agent_id=str(foreign), expected_version=1, expected_agent_version=1,
        capabilities=["engineering"], command_id=str(uuid4()),
    ).status_code == 404
