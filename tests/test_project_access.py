from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException


@pytest.fixture
def team(case):
    for user in ("lin", "chen", "guest"):
        assert case.login(user).status_code == 303
    with case.app.state.transaction() as tx:
        case.project = tx.execute("SELECT id FROM projects").fetchone()["id"]
    return case


def _post(team, user, path, **fields):
    return team.post(user, path, **({"command_id": uuid4(), "expected_version": 1} | fields))


def _roles(team, user, roles, *, project=None, operator="lin", **fields):
    return _post(team, operator, f"/projects/{project or team.project}/members",
                 target_id=team.me(user), roles=roles, **fields)


def _create(team, name="发布计划", **fields):
    result = _post(team, "lin", "/projects", name=name, **fields)
    assert result.status_code == 303
    return UUID(result.headers["location"].split("/")[2])


def test_org_is_not_project_membership(team):
    guest = team.clients["guest"]
    assert "产品研发试点" not in team.home("guest").text
    unrelated_project_status = guest.get(f"/projects/{team.project}").status_code
    assert unrelated_project_status == 404
    assert guest.get(f"/projects/{team.project}/members").status_code == 404
    assert _post(team, "guest", "/projects", name="无权限").status_code == 403
    assert _roles(team, "guest", ["owner"], operator="guest").status_code == 404
    assert _roles(team, "guest", ["owner"], operator="chen").status_code == 403


def test_third_member_can_share(team):
    draft = _post(team, "guest", "/drafts", goal="第三人分享的内容", private_note="保密细节")
    draft_id = draft.headers["location"].split("draft_id=")[1]
    params = {"draft_id": draft_id, "project_id": team.project, "fields": ["goal"]}
    assert _roles(team, "guest", ["observer"]).status_code == 303
    viewer_publish_status = _post(team, "guest", "/shares", **params, preview_token="0" * 64).status_code
    assert viewer_publish_status == 403
    assert team.clients["guest"].get("/private", params=params).status_code == 403

    assert _roles(team, "guest", ["collaborator", "reviewer"], expected_version=2).status_code == 303
    preview = team.clients["guest"].get("/private", params=params)
    assert preview.status_code == 200
    form = preview.text.split('id="share-preview"', 1)[1]
    token = form.split('name="preview_token" value="', 1)[1].split('"', 1)[0]
    command = form.split('name="command_id" value="', 1)[1].split('"', 1)[0]
    member_publish_status = _post(team, "guest", "/shares", **params, preview_token=token, command_id=command).status_code
    assert member_publish_status == 303
    recipient = team.clients["chen"].get("/private")
    assert recipient.text.count("第三人分享的内容") == 1 and "保密细节" not in recipient.text
    assert _roles(team, "chen", [], expected_version=3).status_code == 303
    assert "第三人分享的内容" not in team.clients["chen"].get("/private").text
    assert "第三人分享的内容" in team.clients["lin"].get("/private").text


def test_roles_differ_by_project(team):
    other = _create(team)
    assert _roles(team, "chen", ["reviewer", "observer"], project=other).status_code == 303
    from worklore.identity.session import SESSION_COOKIE, find_session
    from worklore.projects.access import eligible_members, require_capability

    with team.app.state.transaction() as tx:
        actor = find_session(tx, team.clients["chen"].cookies[SESSION_COOKIE]).actor
        owner = find_session(tx, team.clients["lin"].cookies[SESSION_COOKIE]).actor
        assert [row["actor_id"] for row in eligible_members(tx, owner, other, "review")] == [actor.id]
        assert eligible_members(tx, owner, team.project, "review") == []
        assert require_capability(tx, actor, team.project, "share")["roles"] == ["technical"]
        assert require_capability(tx, actor, other, "review")["roles"] == ["observer", "reviewer"]
        for project, capability in ((team.project, "review"), (other, "share"), (other, "manage_members")):
            with pytest.raises(HTTPException) as denied:
                require_capability(tx, actor, project, capability)
            assert denied.value.status_code == 403


def test_transfer_required_for_project_owner(team):
    assert _roles(team, "lin", ["observer"]).status_code == 409
    assert _roles(team, "lin", [], successor_id=team.me("lin")).status_code == 422
    handoff = _roles(team, "lin", ["observer"], successor_id=team.me("chen"))
    assert handoff.status_code == 303
    assert _roles(team, "lin", ["owner"], expected_version=2).status_code == 403
    assert _roles(team, "guest", ["reviewer"], operator="chen", expected_version=2).status_code == 303
    with team.app.state.transaction() as tx:
        roles = tx.execute(
            """SELECT r.role FROM project_role_assignments r JOIN actors a ON a.id = r.actor_id
               WHERE a.slug = 'chen' AND project_id = %s ORDER BY role""", (team.project,),
        ).fetchall()
        assert roles == [{"role": "owner"}, {"role": "technical"}]


def test_assignment_and_creation_bind_authority_context_and_replay(team):
    assert team.clients["guest"].get("/projects/new").status_code == 403
    assert team.clients["lin"].get("/projects/new").status_code == 200
    assert _post(team, "lin", "/projects", name="  ").status_code == 422
    command_id = uuid4()
    project = _create(team, command_id=command_id)
    assert _create(team, command_id=command_id) == project
    assert _post(team, "lin", "/projects", name="重放", command_id=command_id).status_code == 409
    path = f"/projects/{project}/members"
    page = team.clients["lin"].get(path)
    assert page.status_code == 200 and "@guest" in page.text and "@chen" in page.text
    assert _roles(team, "chen", ["engineering"], project=project).status_code == 422
    assert _post(team, "lin", path, target_id=uuid4(), roles=["reviewer"]).status_code == 404
    assert _roles(team, "chen", ["owner"], project=project, csrf_token="bad").status_code == 403
    assert _roles(team, "chen", ["owner"], project=project, context_version=999).status_code == 409
    change = {"project": project, "command_id": uuid4()}
    assert _roles(team, "chen", ["owner", "reviewer"], **change).status_code == 303
    assert _roles(team, "chen", ["reviewer", "owner"], **change).status_code == 303
    assert _roles(team, "chen", ["reviewer"], **change).status_code == 409
    assert _roles(team, "guest", ["observer"], project=project).status_code == 409
    assert _roles(team, "lin", [], operator="chen", project=project, expected_version=2).status_code == 303
    assert _roles(team, "chen", ["reviewer", "owner"], **change).status_code == 404
    assert _post(team, "lin", "/projects", name="发布计划", command_id=command_id).status_code == 404


def test_grant_and_preview_do_not_revive_after_role_downgrade(team):
    from worklore.identity.policy import read_delegated_fields
    from worklore.identity.session import Actor

    response = _post(team, "chen", "/drafts", goal="仅交付一份")
    draft_id = UUID(response.headers["location"].split("draft_id=")[1])
    params = {"draft_id": draft_id, "project_id": team.project, "fields": ["goal"]}
    with team.app.state.transaction() as tx:
        assistant = Actor(**tx.execute(
            "SELECT id, kind, owner_id, org_id FROM actors WHERE slug = 'chen-assistant'"
        ).fetchone())
    grant = params | {"assistant_id": assistant.id, "call_limit": 2, "minutes": 10, "command_id": uuid4()}
    assert _post(team, "chen", "/grants", **grant).status_code == 303
    with team.app.state.transaction() as tx:
        grant_id, values = read_delegated_fields(tx, assistant, draft_id, team.project)
        assert values == {"goal": "仅交付一份"}
    preview = team.clients["chen"].get("/private", params=params)
    form = preview.text.split('id="share-preview"', 1)[1]
    proof = {key: form.split(f'name="{key}" value="', 1)[1].split('"', 1)[0] for key in ("preview_token", "command_id")}
    assert _roles(team, "chen", ["reviewer"]).status_code == 303
    assert _post(team, "chen", "/grants", **grant).status_code == 403
    assert _post(team, "chen", "/shares", **params, **proof).status_code == 403
    assert _roles(team, "chen", ["technical"], expected_version=2).status_code == 303
    assert _post(team, "chen", "/shares", **params, **proof).status_code in (403, 409)
    with team.app.state.transaction() as tx:
        assert tx.execute("SELECT revoked_at FROM private_grants WHERE id=%s", (grant_id,)).fetchone()["revoked_at"]
        with pytest.raises(HTTPException) as denied:
            read_delegated_fields(tx, assistant, draft_id, team.project)
        assert denied.value.status_code == 403
        assert not tx.execute("SELECT 1 FROM project_shares").fetchone()


def test_concurrent_role_forms_only_apply_one_version(team):
    from worklore.identity.session import SESSION_COOKIE, find_session
    from worklore.projects.access import assign_roles

    with team.app.state.transaction() as tx:
        owner = find_session(tx, team.clients["lin"].cookies[SESSION_COOKIE]).actor
        target = find_session(tx, team.clients["guest"].cookies[SESSION_COOKIE]).actor.id
    start = Barrier(2, timeout=10)

    def assign(role):
        try:
            with team.app.state.transaction() as tx:
                start.wait()
                return assign_roles(tx, owner, team.project, target, {role}, expected_version=1)
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(assign, ["collaborator", "reviewer"])) == [2, 409]
    with team.app.state.transaction() as tx:
        rows = tx.execute(
            "SELECT role FROM project_role_assignments WHERE project_id=%s AND actor_id=%s",
            (team.project, target),
        ).fetchall()
        assert len(rows) == 1 and rows[0]["role"] in ("collaborator", "reviewer")
        assert tx.execute("SELECT version FROM projects WHERE id=%s", (team.project,)).fetchone()["version"] == 2


def test_suspending_sole_project_owner_freezes_writes_but_allows_history(team):
    from worklore.identity.session import SESSION_COOKIE, find_session
    from worklore.organizations.members import change_member
    from worklore.projects.access import require_capability

    assert _roles(team, "lin", ["collaborator"], successor_id=team.me("chen")).status_code == 303
    with team.app.state.transaction() as tx:
        admin = find_session(tx, team.clients["lin"].cookies[SESSION_COOKIE]).actor
        target = find_session(tx, team.clients["chen"].cookies[SESSION_COOKIE]).actor
        member = tx.execute("SELECT id, version FROM org_memberships WHERE actor_id = %s", (target.id,)).fetchone()
        suspended = change_member(tx, admin, member["id"], "suspend", member["version"])
    with team.app.state.transaction() as tx:
        project = require_capability(tx, admin, team.project, "view")
        assert project["frozen"] and project["version"] == 3
        with pytest.raises(HTTPException) as blocked:
            require_capability(tx, admin, team.project, "share")
        assert blocked.value.status_code == 409
        with pytest.raises(HTTPException) as unavailable:
            require_capability(tx, target, team.project, "view")
        assert unavailable.value.status_code == 404
    with team.app.state.transaction() as tx:
        change_member(tx, admin, member["id"], "resume", suspended.version)
        project = require_capability(tx, admin, team.project, "share")
        assert not project["frozen"] and project["version"] == 4
