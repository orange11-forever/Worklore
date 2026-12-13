from uuid import uuid4


def test_org_admin_without_project_cannot_change_limits(case):
    with case.app.state.transaction() as tx:
        tx.execute(
            """UPDATE org_memberships SET role='admin' WHERE actor_id IN
               (SELECT id FROM actors WHERE slug='guest')"""
        )
        project = tx.execute("SELECT id, version FROM projects").fetchone()
    assert case.login("guest").status_code == 303
    url = f"/projects/{project['id']}"
    assert case.clients["guest"].get(url).status_code == 404
    assert case.post(
        "guest", url + "/limits", expected_version=project["version"], command_id=str(uuid4()), tool_call_limit=3,
    ).status_code == 404
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT tool_call_limit FROM projects").fetchone()["tool_call_limit"] == 20


def test_cross_org_resource_matrix(case):
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    original = client.get("/private")
    context = {
        "csrf_token": case.csrf(original),
        "context_version": original.text.split('data-context-version="', 1)[1].split('"', 1)[0],
    }
    draft = case.post("lin", "/drafts", expected_version=1, command_id=str(uuid4()),
                      goal="项目内部草稿", private_note="不可向其他组织披露")
    assert draft.status_code == 303
    with case.app.state.transaction() as tx:
        project_id = tx.execute("SELECT id FROM projects").fetchone()["id"]
        agent = tx.execute("SELECT id, version FROM actors WHERE slug='engineering'").fetchone()
        target = tx.execute(
            """SELECT m.id, m.actor_id, m.version FROM org_memberships m
               JOIN accounts c ON c.id=m.account_id WHERE c.login='chen'"""
        ).fetchone()
    assert client.get("/org/members").status_code == 200
    assert client.get(f"/projects/{project_id}/members").status_code == 200
    assert client.get(f"/projects/{project_id}/agents").status_code == 200
    assert case.post("lin", "/organizations", name="另一个团队", command_id=str(uuid4())).status_code == 303
    project = f"/projects/{project_id}"
    private_hits = 0
    for path in (project, project + "/members", project + "/agents", draft.headers["location"]):
        response = client.get(path)
        assert response.status_code == 404
        private_hits += sum(v in response.text for v in ("产品研发试点", "项目内部草稿", "不可向其他组织披露"))
    assert private_hits == 0
    assert "项目内部草稿" not in client.get("/private").text
    assert "陈舟" not in client.get("/org/members").text
    assert "研发智能体" not in client.get("/org/agents").text
    attempts = (
        (project + "/limits", {"tool_call_limit": 1}),
        (project + "/members", {"target_id": str(target["actor_id"]), "roles": "reviewer"}),
        (project + "/agents", {"agent_id": str(agent["id"]), "expected_agent_version": agent["version"],
                                "capabilities": "engineering"}),
        (f"/org/members/{target['id']}", {"action": "remove"}),
        (f"/agents/{agent['id']}/disable", {}),
        (f"/org/agents/{agent['id']}", {"display_name": "被篡改", "model_alias": "default",
                                         "capabilities": "testing", "enabled": "true"}),
    )
    for url, data in attempts:
        fields = data | {"command_id": str(uuid4()), "expected_version": 1}
        stale = client.post(url, data=context | fields, follow_redirects=False)
        assert stale.status_code == 409, url
        assert case.post("lin", url, **fields).status_code == 404, url
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT version FROM projects WHERE id=%s", (project_id,)).fetchone()["version"] == 1
        assert tx.execute("SELECT version FROM actors WHERE id=%s", (agent["id"],)).fetchone() == {"version": 1}
        assert tx.execute(
            "SELECT status, version FROM org_memberships WHERE id=%s", (target["id"],),
        ).fetchone() == {"status": "active", "version": target["version"]}
        assert not tx.execute("SELECT 1 FROM membership_events").fetchone()
        assert not tx.execute("SELECT 1 FROM identity_commands").fetchone()


def test_project_budget_requires_both_admin_and_active_project_authority(case):
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    with case.app.state.transaction() as tx:
        project = tx.execute("SELECT id FROM projects").fetchone()["id"]
        target = tx.execute(
            """SELECT m.id, m.actor_id FROM org_memberships m JOIN accounts c ON c.id=m.account_id
               WHERE c.login='chen'"""
        ).fetchone()
    path = f"/projects/{project}/limits"
    change = {"command_id": str(uuid4()), "expected_version": 1, "tool_call_limit": 8}
    assert case.post("chen", path, **change).status_code == 403
    assert case.post("lin", f"/org/members/{target['id']}", action="promote", expected_version=1,
                     command_id=str(uuid4())).status_code == 303
    assert case.post("chen", path, **change).status_code == 303
    assert case.post("lin", f"/projects/{project}/members", target_id=str(target["actor_id"]),
                     roles="observer", command_id=str(uuid4()), expected_version=2).status_code == 303
    assert case.post("chen", path, **change).status_code == 403
    assert "/limits" not in case.clients["chen"].get(f"/projects/{project}").text
    assert case.post("chen", path, tool_call_limit=1, expected_version=3, command_id=str(uuid4())).status_code == 403
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT tool_call_limit FROM projects").fetchone() == {"tool_call_limit": 8}
