from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from worklore.agents.coordinator import Assignment
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import SESSION_COOKIE, check_org_write, find_session
from worklore.projects.access import CommandID, Csrf, Version, require_capability
from worklore.tasks.handoff import stop
from worklore.verification.artifacts import (
    confirm_coverage,
    coverage_data,
    coverage_valid,
)
from worklore.verification.wl128 import PROBES

CHECK_NAMES = {"owner": "指定负责人", "unassigned": "未分配", "combined": "组合条件", "clear_owner": "清除单项"}


def verification_inbox(tx, actor):
    rows = tx.execute(
        """SELECT a.id,b.title FROM artifacts a JOIN tasks t ON t.output_id=a.id AND t.id=a.task_id
           JOIN workflow_assignments w ON w.baseline_id=a.baseline_id
           JOIN baselines v ON v.id=a.baseline_id JOIN briefs b ON b.id=v.brief_id
           JOIN project_role_assignments r ON r.project_id=a.project_id AND r.actor_id=w.coverage_owner
           JOIN projects p ON p.id=b.project_id
           WHERE a.org_id=%s AND w.coverage_owner=%s AND r.role='owner' AND NOT p.frozen
             AND a.kind='prepare_checks' AND v.version=b.baseline_version""", (actor.org_id, actor.id),
    ).fetchall()
    return [{"category": "待决策", "title": r["title"], "label": "确认用例覆盖", "url": f"/coverage/{r['id']}"}
            for r in rows if not coverage_valid(tx, r["id"])]


def evidence_context(tx, task):
    reports = tx.execute(
        """SELECT r.*,s.commit_sha,s.base_sha,a.display_name FROM verification_reports r
           JOIN snapshots s ON s.id=r.snapshot_id JOIN actors a ON a.id=r.tester_id
           WHERE r.baseline_id=%s ORDER BY r.round DESC""", (task["baseline_id"],)
    ).fetchall()
    files = tx.execute(
        """SELECT kind,source,version,author_id,digest,call_id FROM artifacts
           WHERE task_id=%s ORDER BY version DESC""", (task["id"],)
    ).fetchall()
    suite = tx.execute(
        """SELECT t.output_id FROM tasks t JOIN baselines v ON v.id=t.baseline_id JOIN briefs b ON b.id=v.brief_id
           WHERE v.version=b.baseline_version AND t.kind='prepare_checks' AND t.baseline_id=%s AND t.state='done'""",
        (task["baseline_id"],),
    ).fetchone()
    suite_id = suite and suite["output_id"]
    return {"reports": reports, "files": files, "suite_id": suite_id, "check_names": CHECK_NAMES,
            "covered": bool(suite_id and coverage_valid(tx, suite_id))}


def register_verification(app, templates):
    @app.get("/coverage/{suite_id}")
    def coverage(request: Request, suite_id: UUID):
        from worklore.ui.context import build_shell
        from worklore.ui.render import render

        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            actor = session.actor
            suite = coverage_data(tx, suite_id, actor.org_id)
            if not suite:
                raise HTTPException(404, "用例不可用")
            project = require_capability(tx, actor, suite["project_id"], "view")
            shell = build_shell(tx, request, session, current=f"project:{project['id']}:overview", project_id=project["id"])
            covered = coverage_valid(tx, suite_id)
            can_confirm = actor.id == suite["coverage_owner"] and suite["fingerprint"] and not project["frozen"]
        return render(request, templates, "coverage.html", {
            "shell": shell, "suite": suite, "project": project, "covered": covered, "can_confirm": can_confirm,
            "uuid4": uuid4, "checks": PROBES, "names": CHECK_NAMES,
        })

    @app.post("/coverage/{suite_id}/confirm")
    def confirm(request: Request, suite_id: UUID, command_id: CommandID, expected_version: Version,
                fingerprint: Annotated[str, Form()], csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            confirm_coverage(tx, actor, suite_id, expected_version, command_id, fingerprint)
        return RedirectResponse(f"/coverage/{suite_id}", 303)

    @app.post("/baselines/{baseline_id}/assignments")
    def change(request: Request, baseline_id: UUID, command_id: CommandID, expected_version: Version,
               coverage_owner: Annotated[UUID, Form()], reviewer: Annotated[UUID, Form()],
               technical_owner: Annotated[UUID, Form()], csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            row = tx.execute(
                """SELECT w.*,v.project_id,v.brief_id FROM workflow_assignments w JOIN baselines v ON v.id=w.baseline_id
                   JOIN briefs b ON b.id=v.brief_id AND b.baseline_version=v.version
                   WHERE w.baseline_id=%s AND w.org_id=%s FOR UPDATE OF w""", (baseline_id,actor.org_id),
            ).fetchone()
            if not row:
                raise HTTPException(404, "分工不可用")
            project = require_capability(tx, actor, row["project_id"], "manage_members")
            cmd = Command.prepare(actor,command_id,"assignment.change",
                                  [baseline_id,expected_version,coverage_owner,reviewer,technical_owner])
            if not cmd.replay(tx):
                expect_version(row["version"], expected_version)
                Assignment(coverage_owner, reviewer, technical_owner).check(tx, actor.org_id, project["id"])
                new_coverage = coverage_owner != row["coverage_owner"]
                new_reviewer = reviewer != row["reviewer"]
                tx.execute(
                    """UPDATE workflow_assignments SET version=version+1,coverage_owner=%s,reviewer=%s,technical_owner=%s,
                       coverage_version=coverage_version+%s,review_version=review_version+%s WHERE baseline_id=%s""",
                    (coverage_owner,reviewer,technical_owner,int(new_coverage),int(new_reviewer),baseline_id),
                )
                if new_coverage:
                    task = tx.execute(
                        "SELECT * FROM tasks WHERE baseline_id=%s AND kind='verify' FOR UPDATE", (baseline_id,),
                    ).fetchone()
                    if task["state"] in ("offered", "running", "ready", "done"):
                        stop(tx, task, "waiting", actor.id, "等待新的用例覆盖确认")
                    elif task["state"] in ("paused", "reassign"):
                        tx.execute("UPDATE tasks SET resume_state='waiting' WHERE id=%s", (task["id"],))
                if new_coverage or new_reviewer:
                    tx.execute(
                        """UPDATE tasks SET state='waiting',output_id=NULL,version=version+1,reason='验收分工已调整'
                           WHERE baseline_id=%s AND kind='deliver' AND state IN ('approved','waiting')""",
                        (baseline_id,),
                    )
                cmd.record(tx, baseline_id, expected_version+1, {"membership_id": str(project["membership_id"])})
        return RedirectResponse(f"/projects/{project['id']}#brief-{row['brief_id']}", 303)
