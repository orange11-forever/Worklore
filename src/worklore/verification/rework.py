"""Route one objective result once, without needing a live coordinator."""
from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.session import lock_organization
from worklore.tasks import events
from worklore.tasks.graph import current_baseline
from worklore.tasks.handoff import offer


def route_result(tx: Tx, report_id: UUID) -> str:
    report = tx.execute(
        """SELECT r.*,t.org_id FROM verification_reports r JOIN tasks t ON t.id=r.task_id
           WHERE r.id=%s""", (report_id,),
    ).fetchone()
    if not report:
        raise HTTPException(404, "验证报告不存在")
    lock_organization(tx, report["org_id"])
    done = tx.execute("SELECT state FROM report_routes WHERE report_id=%s", (report_id,)).fetchone()
    if done:
        return done["state"]
    baseline = current_baseline(tx, report["baseline_id"])
    tasks = {r["kind"]: r for r in tx.execute("SELECT * FROM tasks WHERE baseline_id=%s FOR UPDATE", (baseline["id"],))}
    verify, dev, delivery = tasks["verify"], tasks["implement"], tasks["deliver"]
    sender = report["tester_id"]
    if verify["output_id"] != report_id or verify["state"] != "done" or dev["state"] != "done":
        raise HTTPException(409, "当前工作版本与报告不符")
    if report["success"]:
        state = "review"
        tx.execute(
            """UPDATE tasks SET reason='验证通过，等待人工审批',version=version+1
               WHERE id=%s AND state='waiting'""", (delivery["id"],),
        )
        events.record(tx, verify["id"], "verified", sender, "独立检查与回归用例全部通过")
    elif dev["repair_count"] >= 2:
        state = "blocked"
        # A departed technical owner cannot inherit an exception. Route it to
        # an active project owner for a new assignment in that case.
        owner = tx.execute(
            """SELECT r.actor_id FROM workflow_assignments w JOIN project_role_assignments r
               ON r.project_id=%s AND r.org_id=w.org_id
               JOIN org_memberships m ON m.actor_id=r.actor_id AND m.org_id=r.org_id
               JOIN accounts c ON c.id=m.account_id JOIN actors a ON a.id=m.actor_id
               WHERE w.baseline_id=%s AND m.status='active' AND a.enabled AND c.enabled
               AND ((r.role='technical' AND r.actor_id=w.technical_owner) OR r.role='owner')
               ORDER BY (r.role='technical') DESC, r.actor_id LIMIT 1""",
            (baseline["project_id"], baseline["id"]),
        ).fetchone()["actor_id"]
        tx.execute(
            """UPDATE tasks SET state='blocked',responsible_id=%s,reason='自动修复已达上限',stop_code='repair_limit',version=version+1
               WHERE id=%s""", (owner, dev["id"]),
        )
        events.record(tx, dev["id"], "blocked", sender, "自动修复已达上限", recipient_id=owner)
    else:
        state = "rework"
        tx.execute(
            """UPDATE tasks SET state='ready',repair_count=repair_count+1,version=version+1,reason=NULL
               WHERE id=%s""", (dev["id"],),
        )
        events.record(tx, dev["id"], "returned", sender, f"R{report['round']} 未通过", recipient_id=dev["executor_id"])
        offer(tx, dev["id"], dev["executor_id"], [baseline["id"], report_id], sender_id=sender)
        tx.execute(
            """UPDATE tasks SET state='waiting',version=version+1,reason='等待修复后完整复验'
               WHERE id=%s""", (verify["id"],),
        )
    tx.execute("INSERT INTO report_routes (report_id,state) VALUES (%s,%s)", (report_id, state))
    return state
