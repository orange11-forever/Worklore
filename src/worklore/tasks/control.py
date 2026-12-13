"""Human intervention is serialized with claims and live authorization changes."""
from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.policy import project_scope
from worklore.identity.session import lock_organization
from worklore.tasks import events, handoff


def _management(tx: Tx, actor: Actor, task_id: UUID, reason: str, *, intervention=False) -> dict:
    task = handoff.locked(tx, task_id, actor.org_id)
    private = task["kind"] == "personal"
    if actor.kind != "human" or (private and actor.id != task["responsible_id"]):
        raise HTTPException(404, "任务不可用")
    scope = project_scope(tx, actor.org_id, actor.id, task["project_id"])
    if not reason.strip() or len(reason) > 1000:
        raise HTTPException(422, "请填写 1 到 1000 字的操作原因")
    if "owner" not in scope["roles"] and not (private and intervention):
        technical = intervention and "technical" in scope["roles"] and tx.execute(
            "SELECT 1 FROM workflow_assignments WHERE baseline_id=%s AND org_id=%s AND technical_owner=%s",
            (task["baseline_id"], actor.org_id, actor.id),
        ).fetchone()
        if not technical or task["state"] not in {"blocked", "paused"}:
            raise HTTPException(403, "需要项目负责人权限")
    if task["state"] in {"done", "cancelled"}:
        raise HTTPException(409, "任务已经结束")
    return task


def _restore(tx: Tx, task: dict, actor: Actor, action: str, reason: str) -> str:
    if task["stop_code"] == "repair_limit":
        raise HTTPException(409, "自动修复已达上限，请重新确认基线")
    handoff.require_access(tx, task)
    if not handoff.remaining(task):
        raise HTTPException(409, "工具额度不足，请先调整")
    waiting = task["state"] == "waiting" or task["resume_state"] == "waiting" or task["kind"] == "deliver"
    state = "waiting" if waiting else "ready"
    previous = task["reason"] if task["state"] == "waiting" else task["resume_reason"]
    tx.execute(
        """UPDATE tasks SET state=%s,reason=%s,stop_code=NULL,resume_state=NULL,resume_reason=NULL,
                  started_at=NULL,lease_expires_at=NULL,version=version+1 WHERE id=%s""",
        (state, previous if waiting else None, task["id"]),
    )
    events.record(tx, task["id"], action, actor.id, reason.strip(), recipient_id=task["executor_id"])
    return state


def control(tx: Tx, actor: Actor, task_id: UUID, action: str, reason: str) -> str:
    task = _management(tx, actor, task_id, reason, intervention=action in {"pause", "resume"})
    if task["stop_code"] == "repair_limit" and action != "cancel":
        raise HTTPException(409, "自动修复已达上限，请重新确认基线")
    if action == "resume" and task["state"] in {"paused", "blocked"}:
        if task["kind"] in {"baseline", "plan", "notes"}:
            from worklore.agents.coordinator import coordinator
            agent, _ = coordinator(tx, task["project_id"])
            task.update(executor_id=agent.id, responsible_id=actor.id)
            handoff.require_access(tx, task)
            tx.execute("UPDATE tasks SET executor_id=%s,responsible_id=%s WHERE id=%s",
                       (agent.id, actor.id, task_id))
        return _restore(tx, task, actor, "resumed", reason)
    if action == "cancel":
        state = "cancelled"
    elif action == "pause" and task["state"] not in {"paused", "reassign"}:
        state = "paused"
    else:
        raise HTTPException(409, "任务当前状态不允许此操作")
    handoff.stop(tx, task, state, actor.id, reason.strip())
    return state


def set_budget(tx: Tx, owner: Actor, task_id: UUID, limit: int, reason: str) -> int:
    task = _management(tx, owner, task_id, reason)
    if type(limit) is not int or not task["tools_used"] <= limit <= task["project_limit"]:
        raise HTTPException(422, "工具额度不得低于已用次数或超过项目上限")
    tx.execute("UPDATE tasks SET tool_limit=%s,version=version+1 WHERE id=%s", (limit, task_id))
    events.record(tx, task_id, "budget", owner.id, f"{task['tool_limit']} → {limit}，{reason.strip()}")
    return limit


def reassign(tx: Tx, actor: Actor, task_id: UUID, executor_id: UUID, responsible_id: UUID, reason: str) -> str:
    task = _management(tx, actor, task_id, reason)
    if task["kind"] == "personal":
        raise HTTPException(409, "仅可改派分工任务")
    replacement = task | {"executor_id": executor_id, "responsible_id": responsible_id}
    if task["state"] == "paused":
        handoff.require_access(tx, replacement)
        tx.execute("UPDATE tasks SET version=version+1,stop_code='manual',lease_expires_at=NULL WHERE id=%s",
                   (task_id,))
        events.record(tx, task_id, "reassigned", actor.id, reason.strip(), recipient_id=executor_id)
        state = "paused"
    else:
        state = _restore(tx, replacement, actor, "reassigned", reason)
    handoff.finish_run(tx, task, "reassigned")
    tx.execute("UPDATE tasks SET executor_id=%s,responsible_id=%s WHERE id=%s",
               (executor_id, responsible_id, task_id))
    return state


def invalidate_access(tx: Tx, org_id: UUID) -> None:
    """Run in the same transaction as the membership or role change."""
    lock_organization(tx, org_id)
    tasks = tx.execute(
        """SELECT t.*,p.tool_call_limit AS project_limit FROM tasks t JOIN projects p ON p.id=t.project_id
           WHERE t.org_id=%s AND stop_code IS DISTINCT FROM 'repair_limit'
             AND (state IN ('waiting','ready','offered','running','blocked','approved')
             OR (state='paused' AND stop_code='budget'))
           ORDER BY t.id FOR NO KEY UPDATE OF t""", (org_id,),
    ).fetchall()
    for task in tasks:
        handoff.authorized(tx, task)
