from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from worklore.db import Tx
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import (
    CAPABILITY_ROLES,
    PolicyDenied,
    active_human,
    project_scope,
)
from worklore.identity.session import (
    SESSION_COOKIE,
    Actor,
    check_org_write,
    find_session,
    lock_organization,
)
from worklore.ui.context import build_shell
from worklore.ui.render import render

ROLE_LABELS = {
    "owner": "项目负责人", "technical": "技术负责人", "collaborator": "协作成员",
    "reviewer": "审核人", "observer": "观察者",
}


def require_capability(tx: Tx, actor: Actor, project_id: UUID, capability: str) -> dict:
    """Return the current human authority, locked through the caller's transaction."""
    if actor.kind != "human":
        raise PolicyDenied("project_unavailable", missing=True)
    return project_scope(tx, actor.org_id, actor.id, project_id, capability)


def _creator(tx: Tx, creator: Actor) -> dict:
    if creator.kind != "human":
        raise PolicyDenied("member_unavailable", missing=True)
    member = active_human(tx, creator.org_id, creator.id)
    if member["role"] not in {"owner", "admin"}:
        raise HTTPException(403, "只有组织所有者或管理员可以创建项目")
    return member


def insert_assignments(tx: Tx, org_id: UUID, project_id: UUID, target: UUID, roles: set[str]) -> None:
    """Insert already-authorized assignments without replacing existing roles or membership identity."""
    if not roles:
        return
    tx.execute(
        """INSERT INTO project_members (org_id, project_id, actor_id)
           VALUES (%s, %s, %s) ON CONFLICT (project_id, actor_id) DO NOTHING""",
        (org_id, project_id, target),
    )
    tx.execute(
        """INSERT INTO project_role_assignments (org_id, project_id, actor_id, role)
           SELECT %s, %s, %s, unnest(%s::text[]) ON CONFLICT DO NOTHING""",
        (org_id, project_id, target, sorted(roles)),
    )


def create_project(tx: Tx, creator: Actor, name: str, *, command_id: UUID | None = None,
                   expected_version: int = 1) -> UUID:
    lock_organization(tx, creator.org_id)
    member = _creator(tx, creator)
    name = name.strip()
    if not 1 <= len(name) <= 80 or not name.isprintable():
        raise HTTPException(422, "项目名称须为 1 到 80 个可显示字符")
    command = Command.prepare(creator, command_id or uuid4(), "project.create", [name, expected_version])
    receipt = command.receipt(tx)
    if receipt:
        require_capability(tx, creator, receipt["result_id"], "view")
        return receipt["result_id"]
    expect_version(1, expected_version)
    project = tx.execute(
        """INSERT INTO projects (org_id, slug, name) VALUES (%s, %s, %s) RETURNING id, version""",
        (creator.org_id, f"project-{uuid4().hex[:12]}", name),
    ).fetchone()
    insert_assignments(tx, creator.org_id, project["id"], creator.id, {"owner"})
    return command.record(tx, project["id"], project["version"], {
        "org_role": member["role"], "org_membership_version": member["version"],
        "actor_version": member["actor_version"],
    })


def _other_owner(tx: Tx, org_id: UUID, project_id: UUID, target: UUID) -> bool:
    return tx.execute(
        """SELECT 1 FROM project_role_assignments r
           JOIN org_memberships m USING (org_id, actor_id)
           JOIN accounts c ON c.id = m.account_id
           JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           WHERE r.org_id = %s AND r.project_id = %s AND r.actor_id <> %s AND r.role = 'owner'
             AND m.status = 'active' AND c.enabled AND a.enabled LIMIT 1""",
        (org_id, project_id, target),
    ).fetchone() is not None


def assign_roles(tx: Tx, actor: Actor, project_id: UUID, target: UUID, roles: set[str], *,
                 successor_id: UUID | None = None, command_id: UUID | None = None,
                 expected_version: int | None = None) -> int:
    """Replace one human's complete role set and, if needed, hand off ownership atomically."""
    lock_organization(tx, actor.org_id)
    tx.execute("SELECT id FROM projects WHERE id = %s AND org_id = %s FOR NO KEY UPDATE",
               (project_id, actor.org_id))
    scope = require_capability(tx, actor, project_id, "manage_members")
    if roles - ROLE_LABELS.keys():
        raise HTTPException(422, "请选择有效的真人项目角色")
    command = Command.prepare(actor, command_id or uuid4(), "project.assign_roles", [
        project_id, target, sorted(roles), successor_id, expected_version,
    ])
    receipt = command.receipt(tx)
    if receipt:
        return receipt["result_version"]
    if expected_version is not None:
        expect_version(scope["version"], expected_version)
    active_human(tx, actor.org_id, target)
    keys = (actor.org_id, project_id, target)
    previous = {row["role"] for row in tx.execute(
        """SELECT role FROM project_role_assignments
           WHERE org_id = %s AND project_id = %s AND actor_id = %s""", keys,
    )}
    leaving_owner = "owner" in previous and "owner" not in roles
    if successor_id is not None:
        if not leaving_owner or successor_id == target:
            raise HTTPException(422, "仅在转交项目负责人时选择其他成员接任")
        project_scope(tx, actor.org_id, successor_id, project_id, "view")
        insert_assignments(tx, actor.org_id, project_id, successor_id, {"owner"})
    elif leaving_owner and not _other_owner(tx, actor.org_id, project_id, target):
        raise HTTPException(409, "请先选择另一位在用的项目成员接任负责人")
    if not roles and not previous:
        raise HTTPException(422, "请至少选择一项项目角色")
    if not roles:
        # The membership deletion trigger revokes all remaining grants in this scope.
        tx.execute("DELETE FROM project_members WHERE org_id = %s AND project_id = %s AND actor_id = %s", keys)
    else:
        insert_assignments(tx, actor.org_id, project_id, target, roles)
        tx.execute(
            """DELETE FROM project_role_assignments WHERE org_id = %s AND project_id = %s AND actor_id = %s
               AND NOT (role = ANY(%s::text[]))""", (*keys, sorted(roles)),
        )
        if roles.isdisjoint(CAPABILITY_ROLES["share"]):
            tx.execute(
                """UPDATE private_grants SET revoked_at = clock_timestamp(), version = version + 1
                   WHERE org_id = %s AND project_id = %s AND owner_id = %s AND revoked_at IS NULL""", keys,
            )
    version = tx.execute(
        "UPDATE projects SET version = version + 1 WHERE id = %s AND org_id = %s RETURNING version",
        (project_id, actor.org_id),
    ).fetchone()["version"]
    from worklore.tasks.control import invalidate_access
    invalidate_access(tx, actor.org_id)
    command.record(tx, project_id, version, {
        "membership_id": str(scope["membership_id"]), "roles": scope["roles"],
        "org_role": scope["org_role"], "org_membership_version": scope["org_membership_version"],
        "actor_version": scope["actor_version"],
        "project_version": scope["version"], "target_id": str(target), "previous_roles": sorted(previous),
        "assigned_roles": sorted(roles), "successor_id": str(successor_id) if successor_id else None,
    })
    return version


def handle_member_transition(tx: Tx, org_id: UUID, actor_id: UUID, action: str) -> None:
    """Called before the organization membership changes, under the same organization lock."""
    lock_organization(tx, org_id)
    if action not in {"suspend", "resume", "remove", "leave"}:
        raise HTTPException(422, "无效的成员状态变更")
    projects = tx.execute(
        """SELECT p.id, p.frozen, EXISTS (
               SELECT 1 FROM project_role_assignments r WHERE r.project_id = p.id
               AND r.actor_id = m.actor_id AND r.role = 'owner'
           ) AS is_owner FROM projects p JOIN project_members m ON m.org_id = p.org_id AND m.project_id = p.id
           WHERE p.org_id = %s AND m.actor_id = %s ORDER BY p.id FOR NO KEY UPDATE OF p""",
        (org_id, actor_id),
    ).fetchall()
    for project in projects:
        if project["is_owner"] and not _other_owner(tx, org_id, project["id"], actor_id):
            if action in {"remove", "leave"}:
                raise HTTPException(409, "请先转交负责的项目，再退出或移除成员")
            project["frozen"] = action == "suspend"
    for project in projects:
        tx.execute(
            "UPDATE projects SET frozen = %s, version = version + 1 WHERE id = %s",
            (project["frozen"], project["id"]),
        )


def eligible_members(tx: Tx, actor: Actor, project_id: UUID, capability: str) -> list[dict]:
    """Find active project humans with the named capability. Recheck when they act."""
    require_capability(tx, actor, project_id, "manage_members")
    return tx.execute(
        """SELECT m.actor_id, a.display_name, c.login AS username
           FROM org_memberships m JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           JOIN accounts c ON c.id = m.account_id
           WHERE m.org_id = %s AND m.status = 'active' AND a.enabled AND c.enabled
             AND EXISTS (SELECT 1 FROM project_role_assignments r
                         WHERE r.project_id = %s AND r.org_id = m.org_id AND r.actor_id = m.actor_id
                           AND r.role = ANY(%s::text[]))
           ORDER BY a.display_name, c.login_key""",
        (actor.org_id, project_id, list(CAPABILITY_ROLES.get(capability, ()))),
    ).fetchall()


_PAGE_SIZE = 20


def _members_page(tx: Tx, org_id: UUID, project_id: UUID, q: str, page: int) -> list[dict]:
    return tx.execute(
        """SELECT m.actor_id, a.display_name, c.login AS username,
                  m.status = 'active' AND c.enabled AND a.enabled AS active,
                  ARRAY(SELECT role FROM project_role_assignments r WHERE r.org_id = m.org_id
                        AND r.project_id = %s AND r.actor_id = m.actor_id ORDER BY role) AS roles
           FROM org_memberships m
           JOIN accounts c ON c.id = m.account_id
           JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           LEFT JOIN project_members p ON p.org_id = m.org_id AND p.actor_id = m.actor_id AND p.project_id = %s
           WHERE m.org_id = %s AND m.status <> 'removed'
             AND ((m.status = 'active' AND a.enabled AND c.enabled) OR p.actor_id IS NOT NULL)
             AND (strpos(lower(a.display_name), lower(%s)) > 0 OR strpos(lower(c.login), lower(%s)) > 0)
           ORDER BY p.actor_id IS NULL, a.display_name, c.login_key LIMIT %s OFFSET %s""",
        (project_id, project_id, org_id, q, q, _PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE),
    ).fetchall()


Version = Annotated[int, Form(ge=1)]
CommandID = Annotated[UUID, Form()]
Csrf = Annotated[str | None, Form()]


def register_project_routes(app: FastAPI, templates: Jinja2Templates) -> None:
    @app.get("/projects/new")
    def new_project(request: Request):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if session is None:
                return RedirectResponse("/", 303)
            _creator(tx, session.actor)
            shell = build_shell(tx, request, session, current="project.new")
        return render(request, templates, "project_new.html", {"shell": shell, "uuid4": uuid4})

    @app.post("/projects")
    def add_project(request: Request, name: Annotated[str, Form(max_length=80)], command_id: CommandID,
                    expected_version: Version, csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            project_id = create_project(tx, session.actor, name, command_id=command_id, expected_version=expected_version)
        return RedirectResponse(f"/projects/{project_id}/members", 303)

    @app.get("/projects/{project_id}/members")
    def project_members(request: Request, project_id: UUID, q: Annotated[str, Query(max_length=64)] = "",
                        page: Annotated[int, Query(ge=1, le=100000000)] = 1):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if session is None:
                return RedirectResponse("/", 303)
            project = require_capability(tx, session.actor, project_id, "manage_members")
            if "\x00" in q:
                raise HTTPException(422, "搜索内容无效")
            members = _members_page(tx, session.actor.org_id, project_id, q.strip(), page)
            successors = eligible_members(tx, session.actor, project_id, "view")
            shell = build_shell(tx, request, session, current=f"project:{project_id}:members", project_id=project_id)
        return render(request, templates, "project_members.html", {
            "shell": shell, "uuid4": uuid4, "project": project, "members": members[:_PAGE_SIZE],
            "successors": successors, "page": page, "has_next": len(members) > _PAGE_SIZE, "q": q,
            "labels": ROLE_LABELS,
        })

    @app.post("/projects/{project_id}/members")
    def save_roles(request: Request, project_id: UUID, target_id: Annotated[UUID, Form()],
                   expected_version: Version, command_id: CommandID, roles: Annotated[list[str] | None, Form()] = None,
                   successor_id: Annotated[UUID | None, Form()] = None, csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            selected = set(roles or [])
            assign_roles(tx, session.actor, project_id, target_id, selected, successor_id=successor_id,
                         command_id=command_id, expected_version=expected_version)
        if target_id == session.actor.id and "owner" not in selected:
            return RedirectResponse(f"/projects/{project_id}" if selected else "/inbox", 303)
        return RedirectResponse(f"/projects/{project_id}/members", 303)
