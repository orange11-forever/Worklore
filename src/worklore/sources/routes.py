from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from worklore.goals.contracts import WriteRequest
from worklore.goals.scope import authority, unavailable
from worklore.identity.accounts import Actor
from worklore.identity.policy import PolicyDenied, project_scope
from worklore.identity.session import SESSION_COOKIE, check_org_write, find_session
from worklore.ui.context import build_shell
from worklore.ui.render import render

from . import catalog


class SourceForm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    binding_id: UUID
    action: Literal["approve", "revoke", "enable", "disable"]
    readers: list[UUID] = Field(default_factory=list)
    expected_version: int = Field(ge=1)
    command_id: UUID
    csrf_token: str | None = None
    context_version: int


def _readers(tx, actor, project_id, key):
    rows = tx.execute(
        """SELECT a.id,a.display_name,a.kind,r.identity FROM project_members m JOIN actors a ON a.id=m.actor_id
           LEFT JOIN source_readers r ON r.actor_id=a.id AND r.binding_id=%s
           WHERE m.org_id=%s AND m.project_id=%s AND a.enabled ORDER BY a.kind,a.display_name,a.id""",
        (key, actor.org_id, project_id),
    ).fetchall()
    for row in rows:
        person = Actor(row["id"], actor.org_id, row["kind"], None)
        try:
            stamp = authority(tx, person, project_id)
        except PolicyDenied:
            continue
        yield row | {"selected": row["identity"] == stamp}


def register_source_routes(app: FastAPI, templates):
    @app.get("/org/sources")
    @app.get("/projects/{project_id}/sources")
    def view(request: Request, project_id: UUID | None = None):
        org_page = "project_id" not in request.path_params
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            actor = session.actor
            if org_page:
                catalog.require_manager(tx, actor)
                project_id = None
            else:
                project_scope(tx, actor.org_id, actor.id, project_id, "manage_agents")
            bindings = tx.execute(
                """SELECT b.*,s.commit_sha,s.omitted,s.origin FROM source_bindings b
                   LEFT JOIN source_snapshots s ON s.id=b.snapshot_id
                   WHERE b.org_id=%s AND (%s::uuid IS NULL OR b.project_id=%s) ORDER BY b.alias,b.id""",
                (actor.org_id, project_id, project_id),
            ).fetchall()
            for row in bindings:
                try:
                    spec=catalog.configuration(actor.org_id,row["project_id"],row["alias"])
                    row["invalid"]=spec.fingerprint!=row["config_digest"]
                    row["development"]=spec.development
                except ValueError:
                    row["invalid"]=True
            readers = list(_readers(tx, actor, project_id, bindings[0]["id"])) if project_id and bindings else []
            shell = build_shell(tx, request, session, current="org.sources", project_id=project_id)
        return render(request, templates, "sources.html", {
            "shell": shell, "bindings": bindings, "project_id": project_id, "readers": readers, "uuid4": uuid4})

    @app.post("/org/sources")
    @app.post("/projects/{project_id}/sources")
    def manage(request: Request, form: Annotated[SourceForm, Form()], project_id: UUID | None = None):
        org_page = "project_id" not in request.path_params
        if org_page != (form.action in ("approve", "revoke")):
            raise HTTPException(422, "操作与管理范围不符")
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, form.csrf_token).actor
            write = WriteRequest(actor, form.command_id, form.expected_version)
            key = form.binding_id
            if org_page:
                (catalog.approve if form.action == "approve" else catalog.revoke)(tx, write, key)
                return RedirectResponse("/org/sources", 303)
            if not tx.execute("SELECT 1 FROM source_bindings WHERE id=%s AND project_id=%s AND org_id=%s",
                              (key, project_id, actor.org_id)).fetchone():
                raise unavailable()
            if form.action == "enable":
                catalog.enable(tx, write, key, tuple(form.readers))
            else:
                catalog.disable(tx, write, key)
        return RedirectResponse(f"/projects/{project_id}/sources", 303)
