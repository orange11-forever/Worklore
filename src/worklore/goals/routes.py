from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from worklore.identity.accounts import Actor
from worklore.identity.policy import PolicyDenied, project_scope
from worklore.identity.session import (
    SESSION_COOKIE,
    check_org_write,
    find_session,
    lock_organization,
)
from worklore.sources import sync
from worklore.ui.context import build_shell
from worklore.ui.render import render

from . import analysis, decisions, operations, planner, service, workspace
from .contracts import GoalQuery, GoalScope, WriteRequest
from .scope import authority, unavailable


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: UUID
    csrf_token: str
    context_version: int
    expected_version: int = Field(ge=1)
    preview: str = Field(pattern="^[a-f0-9]{64}$")


class PlanForm(Submission):
    baseline_id: UUID


class ControlForm(Submission):
    action: Literal["pause", "resume", "cancel", "reassign"]
    reason: str
    executor_id: UUID | None = None


class EvidenceForm(Submission):
    source_id: UUID
    reason: str


class DecisionForm(Submission):
    choice: Literal["clarify", "change_scope"]
    reason: str


class ProgressForm(Submission):
    question: str = Field(min_length=1, max_length=1000)


class QueryForm(Submission):
    text: str = Field(default="", max_length=4000)
    refs: list[UUID] = Field(default_factory=list, max_length=500)
    coordinator_id: UUID


class ConfirmForm(Submission):
    draft_id: UUID
    agents: list[UUID] = Field(min_length=1)
    model_limit: int = Field(ge=1, le=48)


def _session(tx, request):
    token = request.cookies.get(SESSION_COOKIE)
    initial = find_session(tx, token)
    if not initial:
        raise HTTPException(401, "请先登录")
    lock_organization(tx, initial.actor.org_id)
    session = find_session(tx, token, lock=True)
    if not session or session.actor != initial.actor:
        raise HTTPException(409, "会话已变更")
    return session


def _choices(tx, actor, project_id):
    agents = tx.execute(
        """SELECT DISTINCT a.id,a.display_name,c.model_alias,
              'coordinator'=ANY(array_agg(r.role)) AS coordinator
           FROM project_role_assignments r JOIN actors a ON a.id=r.actor_id AND a.org_id=r.org_id
           JOIN agent_configs c ON c.actor_id=a.id AND c.org_id=a.org_id
           WHERE r.org_id=%s AND r.project_id=%s AND a.enabled AND a.kind='org_agent'
             AND r.role=ANY(c.capabilities) AND 'project_read'=ANY(c.tools)
           GROUP BY a.id,c.model_alias ORDER BY a.display_name,a.id""", (actor.org_id, project_id),
    ).fetchall()
    shares = tx.execute(
        """SELECT s.id,s.fields,a.display_name FROM project_shares s JOIN actors a ON a.id=s.owner_id
           WHERE s.org_id=%s AND s.project_id=%s ORDER BY s.created_at DESC""", (actor.org_id, project_id),
    ).fetchall()
    files, snapshot = (), None
    try:
        current = sync.access(tx, actor, project_id)
        if current["snapshot_id"]:
            snapshot = tx.execute(
                """SELECT s.commit_sha,s.omitted,b.synced_at,b.status,b.alias,s.origin
                   FROM source_bindings b JOIN source_snapshots s ON s.id=b.snapshot_id
                   WHERE b.snapshot_id=%s""", (current["snapshot_id"],),
            ).fetchone()
            if current["status"] != "stale":
                files = sync.available(tx, actor, project_id)
    except PolicyDenied:
        pass
    for agent in agents:
        agent["can_read"] = False
        if files:
            try:
                sync.access(tx, Actor(agent["id"], actor.org_id, "org_agent", None), project_id)
                agent["can_read"] = True
            except PolicyDenied:
                pass
    return {"agents": agents, "shares": shares, "files": files, "snapshot": snapshot}


def _history(tx, actor, project_id):
    rows = tx.execute(
        """SELECT b.* FROM briefs b WHERE b.workflow='project' AND b.org_id=%s AND b.project_id=%s
           AND EXISTS (SELECT 1 FROM baseline_drafts d WHERE d.brief_id=b.id)
           ORDER BY b.created_at DESC LIMIT 50""", (actor.org_id, project_id),
    ).fetchall()
    for row in rows:
        try:
            draft, _ = service.visible_proposal(tx, actor, row)
        except HTTPException:
            continue
        yield {"id": row["id"], "title": draft["goal"][:120], "pending": draft["revision"] == row["version"]}


def _excerpts(tx, actor, results, refs):
    by_id = {ref.id: ref for ref in refs}
    output = []
    for item in results:
        key = UUID(item["id"])
        if key not in by_id:
            raise unavailable()
        ref = by_id[key]
        quote = sync.fragments(tx, actor, ref, item["first"], item["last"])
        output.append(item | {"quote": quote, "ref": ref})
    return output


def register_goal_routes(app: FastAPI, templates):
    def page(request, project_id=None, *, brief_id=None, response=None, write=None, csrf=None, progress=None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf) if write else _session(tx, request)
            actor = session.actor
            if write and actor != write.actor:
                raise unavailable()
            if brief_id:
                brief = service.brief_row(tx, actor, brief_id)
                project_id = brief["project_id"]
            scope = project_scope(tx, actor.org_id, actor.id, project_id)
            authority(tx, actor, project_id)
            shell = build_shell(tx, request, session, current=f"project:{project_id}:overview", project_id=project_id)
            context = _choices(tx, actor, project_id)
            context.update(shell=shell, project_id=project_id, uuid4=uuid4, manager="owner" in scope["roles"],
                           can_propose=bool({"owner", "technical", "collaborator"} & set(scope["roles"])),
                           version=scope["version"], replay=False, preview=service.preview(tx, actor, project_id))
            template = "goals.html"
            result, refs = None, ()
            if brief_id:
                template = "goal.html"
                draft, refs = service.visible_proposal(tx, actor, brief)
                brief = brief | {"title": draft["goal"][:120]}
                context["revision_hidden"] = draft["revision"] + 1 < brief["version"]
                result = draft["result"]
                selected = {UUID(r.resource) if r.kind == "share" else r.id for r in refs}
                instruction = tx.execute(
                    "SELECT body FROM evidence_versions WHERE id=ANY(%s) AND kind='instruction'",
                    (draft["source_ids"],),
                ).fetchone()
                usage = tx.execute("SELECT * FROM goal_usage WHERE brief_id=%s", (brief_id,)).fetchone()
                context.update(brief=brief, draft=draft, usage=usage, selected=selected,
                               version=brief["version"], instruction=instruction["body"] if instruction else "",
                               pending=draft["revision"] == brief["version"])
                if brief["baseline_version"]:
                    context.update(workspace.panel(tx, actor, brief, context["manager"]))
                    if context.get("active_plan"):
                        from worklore.development.routes import panel
                        context.update(panel(tx,actor,brief_id))
                if progress is not None:
                    from .progress import visible_claims
                    context["progress_reply"] = visible_claims(progress, context.get("timeline", []))
            else:
                context["goals"] = list(_history(tx, actor, project_id))
                from worklore.development.feedback import shared
                context["development_summaries"]=shared(tx,actor,project_id)
                if response:
                    context["replay"] = response.replay
                    if response.result:
                        row = tx.execute("SELECT * FROM goal_requests WHERE id=%s AND actor_id=%s",
                                         (response.request_id, actor.id)).fetchone()
                        refs = service.resolve_refs(tx, actor, project_id, tuple(row["source_ids"])) if row["source_ids"] else ()
                        agent = Actor(row["agent_id"], actor.org_id, "org_agent", None)
                        if service._stamp(tx, actor, agent, project_id, refs) != row["authority"]:
                            raise unavailable()
                        result = response.result.model_dump(mode="json")
            if result:
                context.update(result=result, facts=_excerpts(tx, actor, result["facts"], refs),
                               impact=_excerpts(tx, actor, result["impact"], refs), sources=refs)
        return render(request, templates, template, context)

    @app.get("/projects/{project_id}/goals")
    def goals(request: Request, project_id: UUID):
        return page(request, project_id)

    @app.get("/goals/{brief_id}")
    def detail(request: Request, brief_id: UUID):
        return page(request, brief_id=brief_id)

    def invoke(request, form, mode, *, project_id=None, brief_id=None):
        def check(tx):
            return check_org_write(tx, request, form.csrf_token).actor

        with app.state.transaction() as tx:
            actor = check(tx)
            if brief_id:
                project_id = service.brief_row(tx, actor, brief_id)["project_id"]
            write = WriteRequest(actor, form.command_id, form.expected_version, form.preview)
        query = GoalQuery(project_id, mode, form.text.strip(), tuple(form.refs), form.coordinator_id, brief_id)
        response = analysis.run(app.state.transaction, app.state.model, write, query, check_session=check)
        if mode == "ask":
            return page(request, project_id, response=response, write=write, csrf=form.csrf_token)
        return RedirectResponse(f"/goals/{response.brief_id}", 303)

    @app.post("/projects/{project_id}/goals/ask")
    def ask(request: Request, project_id: UUID, form: Annotated[QueryForm, Form()]):
        return invoke(request, form, "ask", project_id=project_id)

    @app.post("/projects/{project_id}/goals")
    def propose(request: Request, project_id: UUID, form: Annotated[QueryForm, Form()]):
        return invoke(request, form, "propose", project_id=project_id)

    @app.post("/goals/{brief_id}/revise")
    def revise(request: Request, brief_id: UUID, form: Annotated[QueryForm, Form()]):
        return invoke(request, form, "propose", brief_id=brief_id)

    @app.post("/goals/{brief_id}/confirm")
    def confirm(request: Request, brief_id: UUID, form: Annotated[ConfirmForm, Form()]):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, form.csrf_token).actor
            write = WriteRequest(actor, form.command_id, form.expected_version, form.preview)
            service.confirm(tx, write, brief_id, form.draft_id, GoalScope(tuple(form.agents), form.model_limit))
        return RedirectResponse(f"/goals/{brief_id}", 303)

    def write_request(tx, request, form):
        actor = check_org_write(tx, request, form.csrf_token).actor
        return WriteRequest(actor, form.command_id, form.expected_version, form.preview)

    @app.post("/goals/{brief_id}/plans")
    def start_plan(request: Request, brief_id: UUID, form: Annotated[PlanForm, Form()]):
        with app.state.transaction() as tx:
            write = write_request(tx, request, form)
            goal = operations.goal_for(tx, write.actor, brief_id, manage=True)
            if goal.baseline_id != form.baseline_id:
                raise unavailable()
            if tx.execute("SELECT 1 FROM baseline_drafts d JOIN briefs b ON b.id=d.brief_id "
                          "WHERE b.id=%s AND d.revision=b.version", (brief_id,)).fetchone():
                raise HTTPException(409, "请先确认新目标")
        planner.propose(app.state.transaction, app.state.model, write, goal.baseline_id,
                        check_session=lambda tx: check_org_write(tx, request, form.csrf_token).actor)
        return RedirectResponse(f"/goals/{brief_id}#goal-plan", 303)

    @app.post("/goals/{brief_id}/steps/{task_id}/control")
    def control(request: Request, brief_id: UUID, task_id: UUID, form: Annotated[ControlForm, Form()]):
        with app.state.transaction() as tx:
            operations.intervene(tx, write_request(tx, request, form), brief_id, task_id,
                                 form.action, form.reason, form.executor_id)
        return RedirectResponse(f"/goals/{brief_id}#step-{task_id}", 303)

    @app.post("/goals/{brief_id}/steps/{task_id}/evidence")
    def evidence(request: Request, brief_id: UUID, task_id: UUID, form: Annotated[EvidenceForm, Form()]):
        with app.state.transaction() as tx:
            operations.add_evidence(tx, write_request(tx, request, form), brief_id, task_id,
                                    form.source_id, form.reason)
        return RedirectResponse(f"/goals/{brief_id}#goal-plan", 303)

    @app.post("/goals/{brief_id}/triggers/{trigger_id}/review")
    def review_evidence(request: Request, brief_id: UUID, trigger_id: UUID, form: Annotated[Submission, Form()]):
        with app.state.transaction() as tx:
            operations.review_evidence(tx, write_request(tx, request, form), brief_id, trigger_id)
        return RedirectResponse(f"/goals/{brief_id}#goal-plan", 303)

    @app.post("/goals/{brief_id}/questions/{question_id}/resolve")
    def resolve(request: Request, brief_id: UUID, question_id: UUID, form: Annotated[DecisionForm, Form()]):
        with app.state.transaction() as tx:
            write = write_request(tx, request, form)
            if not tx.execute("""SELECT 1 FROM goal_questions q JOIN baselines v ON v.id=q.baseline_id
                                WHERE q.id=%s AND v.brief_id=%s AND v.org_id=%s""",
                              (question_id, brief_id, write.actor.org_id)).fetchone():
                raise unavailable()
            decisions.resolve(tx, write, question_id, form.choice, form.reason)
        return RedirectResponse(f"/goals/{brief_id}#question-{question_id}", 303)

    @app.post("/goals/{brief_id}/ask")
    def progress(request: Request, brief_id: UUID, form: Annotated[ProgressForm, Form()]):
        from .progress import ask

        with app.state.transaction() as tx:
            write = write_request(tx, request, form)
        reply = ask(app.state.transaction, app.state.model, write, brief_id, form.question,
                    lambda tx: check_org_write(tx, request, form.csrf_token).actor)
        return page(request, brief_id=brief_id, progress=reply, write=write, csrf=form.csrf_token)
