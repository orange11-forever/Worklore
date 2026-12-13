import re
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

from worklore.db import Tx
from worklore.identity.accounts import Actor, validate_display_name
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import active_human
from worklore.identity.session import (
    SESSION_COOKIE,
    check_org_write,
    find_session,
    lock_organization,
)
from worklore.projects.access import insert_assignments, require_capability
from worklore.ui.context import build_shell
from worklore.ui.render import render

CAPABILITIES = {"coordinator": "协调", "engineering": "研发", "testing": "测试"}
TOOLS = {"project_read": "读取项目资料", "propose_change": "提出变更", "run_checks": "运行检查"}
MODELS = {"default": "默认", "fast": "快速", "reasoning": "推理"}


@dataclass(frozen=True)
class AgentConfig:
    org_id: UUID
    display_name: str
    capabilities: Collection[str]
    model_alias: str = "default"
    tools: Collection[str] = ()
    enabled: bool = True
    agent_id: UUID | None = None
    expected_version: int = 1
    command_id: UUID = field(default_factory=uuid4)


def ensure_assistant(tx: Tx, member: Actor) -> UUID:
    """Return this membership's default without re-enabling a disabled identity."""
    if member.kind != "human":
        raise HTTPException(404, "组织身份不可用")
    lock_organization(tx, member.org_id)
    active_human(tx, member.org_id, member.id)
    params = (member.org_id, member.id)
    previous = tx.execute(
        """SELECT id FROM actors WHERE org_id = %s AND owner_id = %s AND is_default_assistant""", params,
    ).fetchone()
    if previous:
        return previous["id"]
    return tx.execute(
        """INSERT INTO actors (org_id, kind, slug, display_name, owner_id, is_default_assistant)
           SELECT org_id, 'personal', %s, display_name || '的助理', id, true
           FROM actors WHERE org_id = %s AND id = %s RETURNING id""",
        (f"assistant-{uuid4()}", *params),
    ).fetchone()["id"]


def seed_agent(tx: Tx, actor_id: UUID, capability: str) -> None:
    """Register a newly created pilot actor before assigning it to a project."""
    tx.execute(
        """INSERT INTO agent_configs (actor_id, org_id, capabilities)
           SELECT id, org_id, ARRAY[%s]::text[] FROM actors WHERE id = %s AND kind = 'org_agent'""",
        (capability, actor_id),
    )


def _restrict_projects(tx: Tx, org_id: UUID, agent_id: UUID, allowed: list[str]) -> None:
    """Invalidate project forms and drop withdrawn grants, retaining unaffected roles."""
    keys = (org_id, agent_id)
    tx.execute(
        """UPDATE projects p SET version = version + 1 FROM project_members m
           WHERE p.id = m.project_id AND p.org_id = m.org_id AND m.org_id = %s AND m.actor_id = %s""", keys,
    )
    tx.execute(
        """DELETE FROM project_role_assignments WHERE org_id = %s AND actor_id = %s
           AND NOT (role = ANY(%s::text[]))""", (*keys, allowed),
    )
    tx.execute(
        """DELETE FROM project_members m WHERE m.org_id = %s AND m.actor_id = %s AND NOT EXISTS (
               SELECT 1 FROM project_role_assignments r
               WHERE r.org_id = m.org_id AND r.project_id = m.project_id AND r.actor_id = m.actor_id
           )""", keys,
    )


def revoke_agent_access(tx: Tx, org_id: UUID, agent_id: UUID) -> None:
    lock_organization(tx, org_id)
    if not tx.execute(
        "SELECT 1 FROM actors WHERE org_id = %s AND id = %s AND kind = 'org_agent' FOR NO KEY UPDATE",
        (org_id, agent_id),
    ).fetchone():
        raise HTTPException(404, "智能体不可用")
    _restrict_projects(tx, org_id, agent_id, [])


def _selection(values: Collection[str], choices: dict[str, str]) -> list[str]:
    if len(set(values)) != len(values) or set(values) - choices.keys():
        raise HTTPException(422, "请选择有效的能力和工具，每项仅可选择一次")
    return sorted(values)


def _agent(tx: Tx, org_id: UUID, agent_id: UUID) -> dict:
    row = tx.execute(
        """SELECT a.version, a.enabled, c.capabilities FROM actors a
           JOIN agent_configs c ON c.actor_id = a.id AND c.org_id = a.org_id
           WHERE a.org_id = %s AND a.id = %s AND a.kind = 'org_agent' FOR NO KEY UPDATE OF a""",
        (org_id, agent_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "智能体不可用")
    return row


def configure_agent(tx: Tx, manager: Actor, config: AgentConfig) -> UUID:
    if manager.org_id != config.org_id or manager.kind != "human":
        raise HTTPException(404, "组织身份不可用")
    lock_organization(tx, manager.org_id)
    member = active_human(tx, manager.org_id, manager.id)
    if member["role"] not in {"owner", "admin"}:
        raise HTTPException(403, "需要组织所有者或管理员权限")
    name = validate_display_name(config.display_name)
    if re.search(r"(?i)(?<![a-z0-9])sk-[a-z0-9_-]{8,}|bearer\s+|api[_ -]?key\s*[:=]", name):
        raise HTTPException(422, "展示名不能包含密钥或访问凭据")
    capabilities = _selection(config.capabilities, CAPABILITIES)
    tools = _selection(config.tools, TOOLS)
    if not capabilities or config.model_alias not in MODELS:
        raise HTTPException(422, "请至少选择一项能力并使用已登记的模型别名")
    command = Command.prepare(manager, config.command_id, "agent.configure", [
        config.agent_id, config.expected_version, name, capabilities, config.model_alias, tools, config.enabled,
    ])
    receipt = command.receipt(tx)
    if receipt:
        current = _agent(tx, manager.org_id, receipt["result_id"])
        expect_version(current["version"], receipt["result_version"])
        return receipt["result_id"]
    if config.agent_id:
        agent_id = config.agent_id
        current = _agent(tx, manager.org_id, agent_id)
        expect_version(current["version"], config.expected_version)
        version = tx.execute(
            """UPDATE actors SET display_name = %s, enabled = %s, version = version + 1
               WHERE org_id = %s AND id = %s RETURNING version""",
            (name, config.enabled, manager.org_id, agent_id),
        ).fetchone()["version"]
        _restrict_projects(tx, manager.org_id, agent_id, capabilities if config.enabled and current["enabled"] else [])
    else:
        expect_version(1, config.expected_version)
        agent_id = tx.execute(
            """INSERT INTO actors (org_id, kind, slug, display_name, enabled)
               VALUES (%s, 'org_agent', %s, %s, %s) RETURNING id""",
            (manager.org_id, f"agent-{uuid4()}", name, config.enabled),
        ).fetchone()["id"]
        version = 1
    tx.execute(
        """INSERT INTO agent_configs (org_id, actor_id, capabilities, model_alias, tools)
           VALUES (%s, %s, %s, %s, %s) ON CONFLICT (actor_id) DO UPDATE SET
           capabilities = EXCLUDED.capabilities, model_alias = EXCLUDED.model_alias, tools = EXCLUDED.tools""",
        (manager.org_id, agent_id, capabilities, config.model_alias, tools),
    )
    from worklore.tasks.control import invalidate_access
    invalidate_access(tx, manager.org_id)
    return command.record(tx, agent_id, version, {
        "role": member["role"], "membership_version": member["version"], "actor_version": member["actor_version"],
        "capabilities": capabilities, "tools": tools, "enabled": config.enabled, "model_alias": config.model_alias,
    })


def assign_agent(
    tx: Tx, owner: Actor, project_id: UUID, agent_id: UUID, capabilities: Collection[str], *,
    expected_version: int, expected_agent_version: int, command_id: UUID,
) -> int:
    """Replace one agent's project grants under both the actor and project revisions."""
    lock_organization(tx, owner.org_id)
    tx.execute("SELECT id FROM projects WHERE org_id = %s AND id = %s FOR NO KEY UPDATE", (owner.org_id, project_id))
    project = require_capability(tx, owner, project_id, "manage_agents")
    target = _agent(tx, owner.org_id, agent_id)
    expect_version(target["version"], expected_agent_version)
    roles = _selection(capabilities, CAPABILITIES)
    if not target["enabled"] or not set(roles).issubset(target["capabilities"]):
        raise HTTPException(403, "智能体已停用或所选能力未获组织授权")
    command = Command.prepare(owner, command_id, "project.assign_agent", [
        project_id, agent_id, roles, expected_version, expected_agent_version,
    ])
    receipt = command.receipt(tx)
    if receipt:
        expect_version(project["version"], receipt["result_version"])
        return receipt["result_version"]
    expect_version(project["version"], expected_version)
    keys = (owner.org_id, project_id, agent_id)
    if roles:
        insert_assignments(tx, *keys, set(roles))
        tx.execute(
            """DELETE FROM project_role_assignments WHERE org_id = %s AND project_id = %s AND actor_id = %s
               AND NOT (role = ANY(%s::text[]))""", (*keys, roles),
        )
    elif not tx.execute(
        "DELETE FROM project_members WHERE org_id = %s AND project_id = %s AND actor_id = %s RETURNING 1", keys,
    ).fetchone():
        raise HTTPException(422, "请至少选择一项项目能力")
    version = tx.execute(
        "UPDATE projects SET version = version + 1 WHERE org_id = %s AND id = %s RETURNING version",
        (owner.org_id, project_id),
    ).fetchone()["version"]
    from worklore.tasks.control import invalidate_access
    invalidate_access(tx, owner.org_id)
    command.record(tx, project_id, version, {
        "membership_id": str(project["membership_id"]), "roles": project["roles"],
        "project_version": project["version"], "agent_id": str(agent_id),
        "agent_version": target["version"], "capabilities": roles,
    })
    return version


def eligible_agents(tx: Tx, project_id: UUID, capability: str) -> list[Actor]:
    """Resolve using the live project grant and organization ceiling in this transaction."""
    if capability not in CAPABILITIES:
        return []
    project = tx.execute(
        "SELECT org_id FROM projects WHERE id = %s AND NOT frozen FOR SHARE", (project_id,),
    ).fetchone()
    if not project:
        return []
    return [Actor(**row) for row in tx.execute(
        """SELECT a.id, a.org_id, a.kind, a.owner_id FROM project_role_assignments r
           JOIN agent_configs c ON c.actor_id = r.actor_id AND c.org_id = r.org_id
           JOIN actors a ON a.id = c.actor_id AND a.org_id = c.org_id
           WHERE r.project_id = %s AND r.org_id = %s AND r.role = %s
             AND r.role = ANY(c.capabilities) AND a.kind = 'org_agent' AND a.enabled
           ORDER BY a.id""",
        (project_id, project["org_id"], capability),
    )]


class _AgentForm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str
    model_alias: str
    capabilities: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    enabled: bool = False
    expected_version: int = Field(ge=1)
    command_id: UUID
    context_version: int
    csrf_token: str | None = None


def register_agent_routes(app: FastAPI, templates: Jinja2Templates) -> None:
    @app.get("/org/agents")
    def org_agents(request: Request):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            if not session.is_admin:
                raise HTTPException(404, "指定页面不可用")
            agents = tx.execute(
                """SELECT a.id, a.kind, a.display_name, a.enabled, a.version,
                          c.capabilities, c.model_alias, c.tools,
                          (SELECT count(*) FROM project_members m
                           JOIN projects p ON p.id = m.project_id AND p.org_id = m.org_id
                           JOIN project_members viewer ON viewer.project_id = p.id AND viewer.org_id = p.org_id
                           WHERE m.actor_id = a.id AND m.org_id = a.org_id AND NOT p.frozen
                             AND viewer.actor_id = %s) AS project_count
                   FROM actors a JOIN agent_configs c ON c.actor_id = a.id AND c.org_id = a.org_id
                   WHERE a.org_id = %s AND a.kind = 'org_agent'
                   ORDER BY a.enabled DESC, a.display_name, a.id""",
                (session.actor.id, session.actor.org_id),
            ).fetchall()
            shell = build_shell(tx, request, session, current="org.agents")
        return render(request, templates, "agents.html", {
            "shell": shell, "agents": agents, "uuid4": uuid4, "models": MODELS,
            "capabilities": CAPABILITIES, "tools": TOOLS,
        })

    def save(request: Request, form: _AgentForm, agent_id: UUID | None = None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, form.csrf_token)
            configure_agent(tx, session.actor, AgentConfig(
                org_id=session.actor.org_id, agent_id=agent_id, display_name=form.display_name,
                model_alias=form.model_alias, capabilities=form.capabilities, tools=form.tools,
                enabled=form.enabled, expected_version=form.expected_version, command_id=form.command_id,
            ))
        return RedirectResponse("/org/agents", 303)

    @app.post("/org/agents")
    def create(request: Request, form: Annotated[_AgentForm, Form()]):
        return save(request, form)

    @app.post("/org/agents/{agent_id}")
    def edit(request: Request, agent_id: UUID, form: Annotated[_AgentForm, Form()]):
        return save(request, form, agent_id)

    @app.get("/projects/{project_id}/agents")
    def project_agents(request: Request, project_id: UUID):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            project = require_capability(tx, session.actor, project_id, "manage_agents")
            agents = tx.execute(
                """SELECT a.id, a.kind, a.display_name, a.version, c.capabilities
                   FROM actors a JOIN agent_configs c ON c.actor_id = a.id AND c.org_id = a.org_id
                   WHERE a.org_id = %s AND a.kind = 'org_agent' AND a.enabled AND cardinality(c.capabilities) > 0
                   ORDER BY a.display_name, a.id""", (session.actor.org_id,),
            ).fetchall()
            assigned = {
                role: {agent.id for agent in eligible_agents(tx, project_id, role)}
                for role in CAPABILITIES
            }
            shell = build_shell(tx, request, session, current=f"project:{project_id}:agents", project_id=project_id)
        return render(request, templates, "project_agents.html", {
            "shell": shell, "project": project, "agents": agents, "uuid4": uuid4,
            "capabilities": CAPABILITIES, "assigned": assigned, "can_configure": session.is_admin,
        })

    @app.post("/projects/{project_id}/agents")
    def assign(
        request: Request, project_id: UUID, agent_id: Annotated[UUID, Form()],
        command_id: Annotated[UUID, Form()], expected_version: Annotated[int, Form(ge=1)],
        expected_agent_version: Annotated[int, Form(ge=1)],
        capabilities: Annotated[list[str] | None, Form()] = None, csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            assign_agent(tx, session.actor, project_id, agent_id, capabilities or (),
                         command_id=command_id, expected_version=expected_version,
                         expected_agent_version=expected_agent_version)
        return RedirectResponse(f"/projects/{project_id}/agents", 303)
