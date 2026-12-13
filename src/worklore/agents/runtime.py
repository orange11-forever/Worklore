"""One task budget across retries, human intervention and worker restarts."""
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.session import lock_organization
from worklore.tasks import handoff
from worklore.tasks.handoff import RUN_LIMIT, Lease


@dataclass(frozen=True)
class Permit:
    task_id: UUID
    command_id: UUID
    action: str
    deadline: datetime


def reserve_call(tx: Tx, lease: Lease, action: str, now: datetime | None = None, *,
                 command_id: UUID | None = None) -> Permit | None:
    task = handoff.live_task(tx, lease, now)
    if not task or (action != "model" and action not in handoff.tools(task)):
        return None
    command_id = command_id or uuid4()
    # A duplicate command is not permission to repeat an external action.
    if tx.execute("SELECT 1 FROM call_reservations WHERE task_id=%s AND command_id=%s",
                  (lease.task_id, command_id)).fetchone():
        return None
    if not handoff.remaining(task):
        handoff.stop(tx, task, "paused", lease.executor_id, "工具调用已达上限", outcome="budget")
        return None
    tx.execute(
        """INSERT INTO call_reservations (task_id,epoch,command_id,action) VALUES (%s,%s,%s,%s)""",
        (lease.task_id, lease.epoch, command_id, action),
    )
    if action != "model":
        tx.execute("UPDATE tasks SET tools_used=tools_used+1 WHERE id=%s", (lease.task_id,))
    return Permit(lease.task_id, command_id, action, task["started_at"] + RUN_LIMIT)


def preparation(tx: Tx, actor: Actor, project_id: UUID, kind: str, resource_id: UUID,
                responsible_id: UUID) -> Lease | None:
    """Synchronous calls are never picked up by a background worker."""
    if kind not in ("personal", "baseline", "plan", "notes"):
        raise HTTPException(422, "准备任务类型无效")
    private = kind == "personal"
    if actor.kind != ("personal" if private else "org_agent") or (private and actor.owner_id != responsible_id):
        raise HTTPException(403, "准备任务身份不匹配")
    lock_organization(tx, actor.org_id)
    previous = tx.execute(
        """SELECT id FROM tasks WHERE org_id=%s AND project_id=%s AND kind=%s
           AND COALESCE(brief_id,resource_id)=%s AND baseline_id IS NULL""",
        (actor.org_id, project_id, kind, resource_id),
    ).fetchone()
    if previous:
        task = handoff.locked(tx, previous["id"], actor.org_id)
        if task["state"] == "cancelled":
            return None
        # A newly signed grant can start a fresh attempt after revocation.
        # Never treat a human pause (even with identical text) as revocation.
        if task["state"] == "paused" and task["stop_code"] != "authorization_changed":
            return None
        if task["state"] == "running":
            if task["lease_expires_at"] > handoff.clock(tx):
                return None
            handoff.stop(tx, task, "blocked", task["executor_id"], "准备任务已超时")
            task = handoff.locked(tx, previous["id"], actor.org_id)
    else:
        task = {"kind": kind, "org_id": actor.org_id, "project_id": project_id, "baseline_id": None,
                "resource_id": resource_id if private else None, "project_limit": 20}
        if not private and not tx.execute(
            "SELECT 1 FROM briefs WHERE id=%s AND org_id=%s AND project_id=%s",
            (resource_id, actor.org_id, project_id),
        ).fetchone():
            raise HTTPException(404, "需求不可用")
    task.update(executor_id=actor.id, responsible_id=responsible_id)
    handoff.require_access(tx, task)
    if previous:
        tx.execute("UPDATE tasks SET executor_id=%s,responsible_id=%s WHERE id=%s",
                   (actor.id, responsible_id, task["id"]))
    else:
        row = tx.execute(
            """INSERT INTO tasks (org_id,project_id,kind,resource_id,brief_id,executor_id,responsible_id,state)
               VALUES (%s,%s,%s,%s,%s,%s,%s,'ready') RETURNING id""",
            (actor.org_id, project_id, kind, task["resource_id"], None if private else resource_id,
             actor.id, responsible_id),
        ).fetchone()
        task = handoff.locked(tx, row["id"], actor.org_id)
    return handoff.start(tx, task)


def fail(tx: Tx, lease: Lease, reason: str) -> None:
    task = handoff.live_task(tx, lease)
    if task:
        handoff.stop(tx, task, "blocked", lease.executor_id, reason)
