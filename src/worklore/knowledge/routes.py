from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from worklore.identity.session import SESSION_COOKIE, check_org_write, find_session
from worklore.knowledge.checklists import curate
from worklore.projects.access import CommandID, Csrf, Version, require_capability
from worklore.ui.context import build_shell
from worklore.ui.render import render


def register_knowledge(app: FastAPI, templates: Jinja2Templates) -> None:
    @app.get("/projects/{project_id}/knowledge")
    def library(request: Request, project_id: UUID):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if session is None:
                return RedirectResponse("/", 303)
            actor = session.actor
            project = require_capability(tx, actor, project_id, "view")
            owner = "owner" in project["roles"]
            proposals = tx.execute(
                """SELECT p.*,r.task_id AS source_task_id FROM knowledge_proposals p
                   JOIN verification_reports r ON r.id=p.source_report_id
                   WHERE p.project_id=%s AND p.org_id=%s
                     AND (%s OR p.state IN ('active','retracted') OR EXISTS (
                           SELECT 1 FROM knowledge_revisions v WHERE v.proposal_id=p.id AND v.number IS NOT NULL))
                   ORDER BY p.created_at DESC,p.id""", (project_id, actor.org_id, owner),
            ).fetchall()
            visible_versions = {proposal["id"]: proposal["version"] for proposal in proposals}
            revisions = tx.execute(
                """SELECT * FROM knowledge_revisions WHERE project_id=%s AND org_id=%s
                     AND proposal_id=ANY(%s) AND number IS NOT NULL ORDER BY number DESC""",
                (project_id, actor.org_id, list(visible_versions)),
            ).fetchall()
            history = {}
            for revision in revisions:
                if revision["version"] <= visible_versions[revision["proposal_id"]]:
                    history.setdefault(revision["proposal_id"], []).append(revision)
            shell = build_shell(tx, request, session, current=f"project:{project_id}:knowledge", project_id=project_id)
        return render(request, templates, "knowledge.html", {
            "shell": shell, "project": project, "proposals": proposals, "history": history,
            "owner": owner, "manager": owner and not project["frozen"], "uuid4": uuid4,
        })

    @app.post("/projects/{project_id}/knowledge/{proposal_id}")
    def decide(request: Request, project_id: UUID, proposal_id: UUID, action: Annotated[str, Form()],
               command_id: CommandID, expected_version: Version, csrf_token: Csrf = None,
               check_text: Annotated[str, Form(max_length=2000)] = "",
               category: Annotated[str, Form(max_length=60)] = ""):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            curate(tx, actor, proposal_id, action, expected_version=expected_version, command_id=command_id,
                   project_id=project_id, check_text=check_text, category=category)
        return RedirectResponse(f"/projects/{project_id}/knowledge#proposal-{proposal_id}", 303)
