"""Signed-in review requests, historical evidence and the designated reviewer's inbox."""
import re
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from worklore.delivery import approval, notes
from worklore.identity.session import (
    SESSION_COOKIE,
    check_org_write,
    find_session,
    lock_organization,
)
from worklore.projects.access import CommandID, Csrf, Version, require_capability
from worklore.ui.context import build_shell
from worklore.ui.render import render
from worklore.verification.reports import current_evidence
from worklore.verification.repository import git
from worklore.verification.routes import CHECK_NAMES

LABELS = {"approve": "已批准，待交付", "return": "已退回", "reject": "已拒绝", None: "待审核"}
DELIVERY_LABELS = {"pending": "等待交付", "pushed": "已推送，等待 PR", "unknown": "需人工核对",
                   "needs_review": "需要重新审核", "delivered": "已交付", "cancelled": "交付已取消"}


def review_inbox(tx, actor):
    entries = []
    rows = tx.execute(
        """SELECT q.id,q.report_id,b.title FROM review_requests q
           JOIN verification_reports r ON r.id=q.report_id
           JOIN workflow_assignments w ON w.baseline_id=r.baseline_id
           JOIN baselines v ON v.id=w.baseline_id JOIN briefs b ON b.id=v.brief_id
           JOIN projects p ON p.id=q.project_id AND NOT p.frozen
           WHERE q.org_id=%s AND q.reviewer_id=%s AND w.reviewer=q.reviewer_id
             AND w.review_version=q.review_version AND v.version=b.baseline_version
             AND NOT EXISTS (SELECT 1 FROM review_decisions d WHERE d.review_id=q.id)
           ORDER BY q.created_at""", (actor.org_id, actor.id),
    ).fetchall()
    for row in rows:
        try:
            source = approval.source(tx, row["report_id"], actor.org_id)
        except HTTPException:
            continue
        note = approval.latest_notes(tx, row["report_id"])
        if note and note["review_id"] == row["id"] and approval.pending(tx, source, note):
            entries.append({"category": "待决策", "title": row["title"], "label": "审核交付",
                            "url": f"/reviews/{row['id']}"})
    for item in tx.execute(
        """SELECT d.id,d.status,b.title FROM deliveries d JOIN tasks t ON t.id=d.task_id
           JOIN briefs b ON b.id=t.brief_id JOIN project_role_assignments r ON r.project_id=d.project_id
           JOIN projects p ON p.id=d.project_id AND NOT p.frozen
           WHERE d.org_id=%s AND r.actor_id=%s AND r.role='owner'
             AND d.status IN ('pushed','unknown','needs_review')
             AND t.state NOT IN ('done','cancelled') ORDER BY d.created_at""", (actor.org_id, actor.id),
    ):
        entries.append({"category": "待决策", "title": item["title"], "label": DELIVERY_LABELS[item["status"]],
                        "url": f"/deliveries/{item['id']}"})
    return entries


def review_context(tx, task, actor):
    if task["kind"] not in ("verify", "deliver") or task["org_id"] != actor.org_id:
        return {}
    report = tx.execute(
        """SELECT r.id FROM verification_reports r JOIN tasks v ON v.id=r.task_id
           WHERE v.baseline_id=%s AND v.kind='verify' AND v.output_id=r.id AND v.state='done' AND r.success""",
        (task["baseline_id"],),
    ).fetchone()
    if not report:
        return {}
    project = require_capability(tx, actor, task["project_id"], "view")
    items = tx.execute(
        """SELECT q.id,q.notes_version,d.decision,d.reason,x.id AS delivery_id,x.status FROM review_requests q
           LEFT JOIN review_decisions d ON d.review_id=q.id
           LEFT JOIN deliveries x ON x.decision_id=d.id
           WHERE q.report_id=%s AND q.org_id=%s ORDER BY notes_version DESC""", (report["id"], actor.org_id),
    ).fetchall()
    data = {"items": items, "report_id": report["id"], "labels": LABELS, "delivery_labels": DELIVERY_LABELS}
    if not current_evidence(tx, report["id"]):
        data["stale"] = True
        return data
    try:
        row = approval.source(tx, report["id"], actor.org_id)
        note = approval.latest_notes(tx, report["id"])
        pending = approval.pending(tx, row, note)
        data.update(version=row["version"], pending=pending, approved=bool(
            note and note["decision"] == "approve" and approval.matches(
                row, note, approval.bind(tx, row, note), approved=True)))
        data["can_request"] = not pending and not project["frozen"] and "owner" in project["roles"]
    except HTTPException:
        if not items:
            return {}
    return data


def _detail(tx, actor, review_id):
    review = approval.review_row(tx, review_id, actor.org_id)
    project = require_capability(tx, actor, review["project_id"], "view")
    report = tx.execute(
        """SELECT r.*,n.summary,b.title,b.brief_id,b.checks FROM verification_reports r
           JOIN delivery_notes n ON n.report_id=r.id JOIN
             (SELECT v.*,f.title FROM baselines v JOIN briefs f ON f.id=v.brief_id) b ON b.id=r.baseline_id
           WHERE n.report_id=%s AND n.version=%s AND n.org_id=%s AND n.project_id=%s""",
        (review["report_id"], review["notes_version"], actor.org_id, project["id"]),
    ).fetchone()
    decision = tx.execute("SELECT * FROM review_decisions WHERE review_id=%s", (review_id,)).fetchone()
    outcome = decision["decision"] if decision else None
    scope = review["scope"]
    active = False
    diff = None
    try:
        if all(re.fullmatch("[0-9a-f]{40}", scope[key]) for key in ("base_sha", "commit_sha")):
            diff = git(project["id"], "diff", scope["base_sha"], scope["commit_sha"])
        if diff and outcome in (None, "approve"):
            row = approval.source(tx, review["report_id"], actor.org_id)
            note = approval.latest_notes(tx, review["report_id"])
            if note["review_id"] == review_id:
                approval.authorize(tx, row, note["requester_id"])
                current = approval.bind(tx, row, note)
                active = current.scope() == scope and approval.matches(row, note, current, approved=bool(decision))
    except (HTTPException, RuntimeError):
        pass
    status = LABELS[outcome] if active or outcome in ("return", "reject") else "已失效"
    delivery = tx.execute("SELECT id,status FROM deliveries WHERE review_id=%s", (review_id,)).fetchone()
    if delivery:
        status = DELIVERY_LABELS[delivery["status"]]
    return {"review": review, "project": project, "report": report, "decision": decision, "status": status,
            "check_names": CHECK_NAMES, "delivery": delivery,
            "scope": scope, "diff": diff, "can_decide": active and not decision and actor.id == review["reviewer_id"],
            "checklist": [{"id": k, "label": v, "href": "#" + k} for k, v in approval.CHECKLIST.items()]}


def register_reviews(app: FastAPI, templates: Jinja2Templates):
    @app.get("/deliveries/{operation_id}")
    def receipt(request: Request, operation_id: UUID):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            op = tx.execute("SELECT * FROM deliveries WHERE id=%s AND org_id=%s",
                            (operation_id, session.actor.org_id)).fetchone()
            if not op:
                raise HTTPException(404, "交付记录不可用")
            project = require_capability(tx, session.actor, op["project_id"], "view")
            shell = build_shell(tx, request, session, current=f"project:{project['id']}:overview",
                                project_id=project["id"])
        return render(request, templates, "delivery.html", {
            "shell": shell, "project": project, "op": op, "label": DELIVERY_LABELS[op["status"]],
        })

    @app.get("/reviews/{review_id}/validity")
    def validity(request: Request, review_id: UUID):
        with app.state.transaction() as tx:
            token = request.cookies.get(SESSION_COOKIE)
            original = find_session(tx, token)
            if not original:
                raise HTTPException(401, "请重新登录")
            lock_organization(tx, original.actor.org_id)
            session = find_session(tx, token, lock=True)
            if not session or session.actor != original.actor:
                raise HTTPException(409, "组织上下文已改变")
            review = approval.review_row(tx, review_id, session.actor.org_id)
            if session.actor.id != review["reviewer_id"]:
                raise HTTPException(403, "仅限指定审核人")
            row = approval.source(tx, review["report_id"], session.actor.org_id)
            note = approval.latest_notes(tx, row["report_id"])
            if not note or note["review_id"] != review_id or not approval.pending(tx, row, note):
                raise approval.changed()
            approval.authorize(tx, row, note["requester_id"])
            return {"fingerprint": review["fingerprint"]}

    @app.post("/reports/{report_id}/reviews")
    def submit(request: Request, report_id: UUID, command_id: CommandID, expected_version: Version,
               csrf_token: Csrf = None):
        review_id = notes.submit(request, csrf_token, report_id, expected_version, command_id)
        return RedirectResponse(f"/reviews/{review_id}", 303)

    @app.get("/reviews/{review_id}")
    def detail(request: Request, review_id: UUID):
        with app.state.transaction() as tx:
            token = request.cookies.get(SESSION_COOKIE)
            original = find_session(tx, token)
            if not original:
                return RedirectResponse("/", 303)
            # Evidence validation also locks the organization. Take it before session or project locks.
            lock_organization(tx, original.actor.org_id)
            session = find_session(tx, token, lock=True)
            if not session or session.actor != original.actor:
                return RedirectResponse("/", 303)
            context = _detail(tx, session.actor, review_id)
            project_id = context["project"]["id"]
            shell = build_shell(tx, request, session, current=f"project:{project_id}:overview", project_id=project_id)
        return render(request, templates, "review.html", context | {"shell": shell, "uuid4": uuid4})

    @app.post("/reviews/{review_id}/decision")
    def decide(request: Request, review_id: UUID, command_id: CommandID, expected_version: Version,
               decision: Annotated[str, Form()], fingerprint: Annotated[str, Form()],
               checks: Annotated[list[str] | None, Form()] = None, reason: Annotated[str, Form(max_length=2000)] = "",
               csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            actor = check_org_write(tx, request, csrf_token).actor
            approval.decide(tx, actor, review_id, decision, reason=reason, checks=checks or (),
                            command_id=command_id, expected_version=expected_version, fingerprint=fingerprint)
        return RedirectResponse(f"/reviews/{review_id}", 303)
