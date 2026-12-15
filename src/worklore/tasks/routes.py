"""Project workflow pages. Every mutation uses the signed-in organisation context."""
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from worklore.agents.coordinator import Assignment, run_proposal
from worklore.briefs.baseline import brief_scope, confirm_baseline
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import SESSION_COOKIE, check_org_write, find_session
from worklore.knowledge.checklists import checklist_category, recommend
from worklore.projects.access import (
    CommandID,
    Csrf,
    Version,
    eligible_members,
    require_capability,
)
from worklore.tasks.control import control, reassign, set_budget
from worklore.tasks.graph import LABELS, ROLES, STATES, candidates
from worklore.tasks.handoff import locked
from worklore.ui.context import build_shell
from worklore.ui.render import render


def inbox(tx, actor):
    items = tx.execute(
        """WITH mine AS (
             SELECT r.project_id, m.membership_id, bool_or(r.role='owner') AS owner,
                    bool_or(r.role IN ('owner','technical','collaborator')) AS responsible
             FROM project_role_assignments r JOIN project_members m USING (org_id,actor_id,project_id)
             JOIN projects p ON p.id=r.project_id WHERE r.actor_id=%s AND r.org_id=%s AND NOT p.frozen
             GROUP BY r.project_id,m.membership_id
           )
           SELECT '待决策' category,b.title,'确认基线' AS label,
                  '/projects/' || b.project_id || '#brief-' || b.id AS url
           FROM mine JOIN briefs b USING (project_id) JOIN baseline_drafts d ON d.brief_id=b.id
           WHERE b.workflow='wl128' AND mine.owner AND d.revision=b.version
           UNION ALL
           SELECT '指派给我',b.title,t.kind,'/tasks/' || t.id
           FROM mine JOIN briefs b USING (project_id) JOIN tasks t ON t.brief_id=b.id
           WHERE b.workflow='wl128' AND mine.responsible AND t.responsible_id=%s AND t.baseline_id IS NOT NULL
             AND t.state NOT IN ('done','cancelled','reassign')
           UNION ALL
           SELECT '待决策',b.title,'重新指派','/tasks/' || t.id FROM mine JOIN briefs b USING(project_id)
           JOIN tasks t ON t.brief_id=b.id WHERE b.workflow='wl128' AND mine.owner AND t.state='reassign'
           UNION ALL
           SELECT '订阅更新',b.title,'基线 V' || b.baseline_version,'/projects/' || b.project_id || '#brief-' || b.id
           FROM mine JOIN briefs b USING (project_id) JOIN brief_subscriptions s
           ON s.brief_id=b.id AND s.membership_id=mine.membership_id WHERE b.workflow='wl128' AND b.baseline_version>0""",
        (actor.id, actor.org_id, actor.id),
    ).fetchall()
    for entry in items:
        entry["label"] = LABELS.get(entry["label"], entry["label"])
    return items


def project_work(tx, actor, project):
    project_id = project["id"]
    owner = "owner" in project["roles"] and not project["frozen"]
    briefs = tx.execute(
        """SELECT b.*,s.membership_id IS NOT NULL AS subscribed FROM briefs b
           LEFT JOIN brief_subscriptions s ON s.brief_id=b.id AND s.membership_id=%s
           WHERE b.workflow='wl128' AND b.project_id=%s ORDER BY b.created_at DESC""", (project["membership_id"], project_id),
    ).fetchall()
    for brief in briefs:
        brief["pending"] = tx.execute(
            "SELECT * FROM baseline_drafts WHERE brief_id=%s AND revision=%s", (brief["id"], brief["version"])
        ).fetchone()
        if owner and brief["pending"] and brief["category"]:
            brief["recommendations"] = recommend(tx, actor, project_id, brief["category"], exclude_brief_id=brief["id"])
        brief["history"] = tx.execute(
            "SELECT * FROM baselines WHERE brief_id=%s ORDER BY version DESC", (brief["id"],)
        ).fetchall()
        brief["tasks"] = tx.execute(
            """SELECT t.*, a.display_name AS executor, h.display_name AS human, v.version AS baseline_version
               FROM tasks t JOIN actors a ON a.id=t.executor_id JOIN actors h ON h.id=t.responsible_id
               JOIN baselines v ON v.id=t.baseline_id WHERE t.brief_id=%s
               ORDER BY v.version DESC,t.created_at,t.kind""", (brief["id"],)
        ).fetchall()
        brief["planned"] = any(t["baseline_version"] == brief["baseline_version"] for t in brief["tasks"])
        if brief["planned"] and owner:
            brief["assignments"] = tx.execute("SELECT * FROM workflow_assignments WHERE baseline_id=%s",
                                               (brief["history"][0]["id"],)).fetchone()
        brief["preparations"] = tx.execute(
            """SELECT * FROM tasks WHERE brief_id=%s AND baseline_id IS NULL AND state<>'done'
               ORDER BY created_at""", (brief["id"],)
        ).fetchall() if owner else []
    shares = tx.execute(
        """SELECT s.id,s.fields,a.display_name FROM project_shares s
           JOIN actors a ON a.id=s.owner_id AND a.org_id=s.org_id WHERE s.project_id=%s ORDER BY s.created_at DESC""",
        (project_id,),
    ).fetchall() if owner and briefs else []
    choices = {c: eligible_members(tx, actor, project_id, c) for c in ("manage_members", "technical", "review")
               if owner and briefs}
    categories = tx.execute(
        "SELECT DISTINCT category FROM knowledge_proposals WHERE project_id=%s AND org_id=%s AND state='active'",
        (project_id, actor.org_id),
    ).fetchall()
    return {"briefs": briefs, "choices": choices, "shares": shares, "manager": owner, "labels": LABELS, "states": STATES,
            "knowledge_categories": sorted({"列表筛选", *(row["category"] for row in categories)})}


def task_scope(tx, actor, task_id, *, write=False):
    row = tx.execute(
        """SELECT t.*,a.display_name AS executor,h.display_name AS human,b.title,
                  v.version AS baseline_version,v.goal,v.checks
           FROM tasks t JOIN actors a ON a.id=t.executor_id JOIN actors h ON h.id=t.responsible_id
           JOIN briefs b ON b.id=t.brief_id JOIN baselines v ON v.id=t.baseline_id
           WHERE b.workflow='wl128' AND t.id=%s AND t.org_id=%s""" + (" FOR UPDATE OF t" if write else ""),
        (task_id, actor.org_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "任务不可用")
    project = require_capability(tx, actor, row["project_id"], "view")
    if write and project["frozen"]:
        raise HTTPException(409, "项目已冻结")
    return row, project


def register_workflow(app: FastAPI, templates: Jinja2Templates):
    @app.post("/projects/{project_id}/briefs")
    def create(request: Request, project_id: UUID, title: Annotated[str, Form(max_length=120)],
               command_id: CommandID, expected_version: Version, csrf_token: Csrf = None,
               category: Annotated[str, Form(max_length=60)] = ""):
        title = title.strip()
        if not title:
            raise HTTPException(422, "请填写需求名称")
        category = checklist_category(category) if category.strip() else None
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            project = require_capability(tx, actor, project_id, "share")
            payload = [project_id, title, expected_version]
            if category is not None:
                payload.append(category)
            cmd = Command.prepare(actor, command_id, "brief.create", payload)
            brief = cmd.replay(tx)
            if not brief:
                expect_version(project["version"], expected_version)
                brief = tx.execute(
                    "INSERT INTO briefs (org_id,project_id,author_id,title,category) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                    (actor.org_id, project_id, actor.id, title, category),
                ).fetchone()["id"]
                cmd.record(tx, brief, 1, {"membership_id": str(project["membership_id"])})
        return RedirectResponse(f"/projects/{project_id}#brief-{brief}", 303)

    @app.post("/briefs/{brief_id}/propose")
    def propose(request: Request, brief_id: UUID, shares: Annotated[list[UUID], Form()], command_id: CommandID,
                expected_version: Version, csrf_token: Csrf = None):
        return RedirectResponse(run_proposal(request, csrf_token, brief_id, expected_version, command_id,
                                             shares=shares), 303)

    @app.post("/briefs/{brief_id}/subscribe")
    def subscribe(request: Request, brief_id: UUID, follow: Annotated[bool, Form()], command_id: CommandID,
                  expected_version: Version, csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            brief, scope = brief_scope(tx, actor, brief_id, "view")
            cmd = Command.prepare(actor, command_id, "brief.follow", [brief_id, follow, expected_version])
            if not cmd.replay(tx):
                expect_version(brief["version"], expected_version)
                tx.execute("INSERT INTO brief_subscriptions VALUES (%s,%s) ON CONFLICT DO NOTHING" if follow else
                           "DELETE FROM brief_subscriptions WHERE brief_id=%s AND membership_id=%s",
                           (brief_id, scope["membership_id"]))
                cmd.record(tx, brief_id, expected_version, {"membership_id": str(scope["membership_id"])})
        return RedirectResponse(f"/projects/{scope['id']}#brief-{brief_id}", 303)

    @app.post("/baselines/{draft_id}/confirm")
    def confirm(request: Request, draft_id: UUID, command_id: CommandID, expected_version: Version,
                csrf_token: Csrf = None, knowledge_seen: Annotated[list[UUID] | None, Form()] = None,
                knowledge_ids: Annotated[list[UUID] | None, Form()] = None,
                knowledge_skip_reason: Annotated[str, Form(max_length=1000)] = ""):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            base = confirm_baseline(tx, actor, draft_id, expected_version, command_id=command_id,
                                    knowledge_seen=knowledge_seen, knowledge_ids=knowledge_ids,
                                    knowledge_skip_reason=knowledge_skip_reason)
        return RedirectResponse(f"/projects/{base.project_id}#brief-{base.brief_id}", 303)

    @app.post("/briefs/{brief_id}/plan")
    def plan(request: Request, brief_id: UUID, coverage_owner: Annotated[UUID, Form()],
             reviewer: Annotated[UUID, Form()], technical_owner: Annotated[UUID, Form()],
             command_id: CommandID, expected_version: Version, csrf_token: Csrf = None):
        selected = Assignment(coverage_owner, reviewer, technical_owner)
        return RedirectResponse(run_proposal(request, csrf_token, brief_id, expected_version, command_id,
                                             assignment=selected), 303)

    @app.get("/tasks/{task_id}")
    def detail(request: Request, task_id: UUID):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            task, project = task_scope(tx, session.actor, task_id)
            shell = build_shell(tx, request, session, current=f"project:{project['id']}:overview", project_id=project["id"])
            comments = tx.execute(
                """SELECT a.display_name,c.* FROM task_comments c JOIN actors a ON a.id=c.actor_id
                   WHERE c.task_id=%s ORDER BY c.created_at""", (task_id,),
            ).fetchall()
            context = {"shell": shell, "task": task, "project": project, "comments": comments, "labels": LABELS,
                           "states": STATES, "uuid4": uuid4}
            manager = "owner" in project["roles"] and not project["frozen"]
            from worklore.delivery.routes import review_context
            from worklore.verification.routes import evidence_context
            context.update(evidence_context(tx, task))
            context["reviews"] = review_context(tx, task, session.actor)
            technical = "technical" in project["roles"] and tx.execute(
                "SELECT 1 FROM workflow_assignments WHERE baseline_id=%s AND technical_owner=%s",
                (task["baseline_id"], session.actor.id),
            ).fetchone() and task["state"] in ("blocked", "paused")
            context.update(manager=manager, technical=technical, events=tx.execute(
                """SELECT e.*,a.display_name FROM task_events e JOIN actors a ON a.id=e.actor_id
                   WHERE e.task_id=%s ORDER BY e.created_at,e.id""", (task_id,),
            ).fetchall(), handoffs=tx.execute(
                """SELECT h.*,a.display_name AS sender,b.display_name AS target FROM handoffs h
                   JOIN actors a ON a.id=h.sender_id JOIN actors b ON b.id=h.target_id
                   WHERE h.task_id=%s ORDER BY h.version DESC""", (task_id,),
            ).fetchall())
            if manager and task["state"] not in {"cancelled","done"}:
                context["people"] = eligible_members(tx, session.actor, project["id"], "share")
                allowed = [a.id for a in candidates(tx, project["id"], ROLES[task["kind"]])]
                context["executors"] = tx.execute(
                    "SELECT id,display_name FROM actors WHERE id=ANY(%s) ORDER BY display_name,id", (allowed,)
                ).fetchall()
        return render(request, templates, "task.html", context)

    @app.post("/tasks/{task_id}/control")
    def intervene(request: Request, task_id: UUID, action: Annotated[str, Form()],
                  reason: Annotated[str, Form(max_length=1000)], command_id: CommandID, expected_version: Version,
                  limit: Annotated[int | None, Form()] = None, executor_id: Annotated[UUID | None, Form()] = None,
                  responsible_id: Annotated[UUID | None, Form()] = None, csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            task = locked(tx, task_id, actor.org_id)
            if task["brief_id"] and not tx.execute(
                "SELECT 1 FROM briefs WHERE id=%s AND workflow='wl128'", (task["brief_id"],)
            ).fetchone():
                raise HTTPException(404, "任务不可用")
            if task["kind"] == "personal" and actor.id != task["responsible_id"]:
                raise HTTPException(404, "任务不可用")
            scope = require_capability(tx, actor, task["project_id"], "view")
            cmd = Command.prepare(actor, command_id, "task.control", [
                task_id, expected_version, action, reason, limit, executor_id, responsible_id,
            ])
            if not cmd.replay(tx):
                expect_version(task["version"], expected_version)
                if action == "budget":
                    set_budget(tx, actor, task_id, limit, reason)
                elif action == "reassign" and executor_id and responsible_id:
                    reassign(tx, actor, task_id, executor_id, responsible_id, reason)
                else:
                    control(tx, actor, task_id, action, reason)
                if task["kind"] == "verify" and action in {"resume", "reassign"}:
                    from worklore.verification.artifacts import advance
                    advance(tx, task["baseline_id"], actor.id)
                cmd.record(tx, task_id, expected_version+1, {"membership_id": str(scope["membership_id"])})
        if task["kind"] == "personal":
            return RedirectResponse(f"/private?draft_id={task['resource_id']}#history-title", 303)
        if not task["baseline_id"]:
            return RedirectResponse(f"/projects/{task['project_id']}#brief-{task['brief_id']}", 303)
        return RedirectResponse(f"/tasks/{task_id}", 303)

    @app.post("/tasks/{task_id}/comments")
    def comment(request: Request, task_id: UUID, body: Annotated[str, Form(max_length=2000)], command_id: CommandID,
                expected_version: Version, csrf_token: Csrf = None):
        if not body.strip():
            raise HTTPException(422, "请填写评论")
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            task, project = task_scope(tx, actor, task_id, write=True)
            if set(project["roles"]) == {"observer"}:
                raise HTTPException(403, "观察者只可查看讨论")
            cmd = Command.prepare(actor, command_id, "task.comment", [task_id, expected_version, body])
            if not cmd.replay(tx):
                expect_version(task["version"], expected_version)
                row = tx.execute("INSERT INTO task_comments (actor_id,task_id,body) VALUES (%s,%s,%s) RETURNING id",
                                 (actor.id, task_id, body)).fetchone()
                cmd.record(tx, row["id"], expected_version, {"membership_id": str(project["membership_id"])})
        return RedirectResponse(f"/tasks/{task_id}", 303)
