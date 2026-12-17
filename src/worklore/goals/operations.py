"""Project-scoped human operations. No controller may fall through to engineering."""
from uuid import UUID

from fastapi import HTTPException

from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import project_scope
from worklore.sources.content import SECRET
from worklore.tasks import control, handoff

from . import dispatch, questions, replan, service
from .scope import load_goal, unavailable


def goal_for(tx, actor, brief_id, *, manage=False):
    brief = service.brief_row(tx, actor, brief_id)
    if manage:
        project_scope(tx, actor.org_id, actor.id, brief["project_id"], "manage_members")
    row = tx.execute("SELECT id FROM baselines WHERE brief_id=%s AND version=%s",
                     (brief_id, brief["baseline_version"])).fetchone()
    if not row:
        raise unavailable()
    return load_goal(tx, actor, row["id"], strict_agents=False)


def _task(tx, write, brief_id, task_id):
    goal = goal_for(tx, write.actor, brief_id, manage=True)
    service._require_preview(tx, write, goal.project_id)
    step = dispatch.current_step(tx, task_id)
    if step["baseline_id"] != goal.baseline_id:
        raise unavailable()
    task = handoff.locked(tx, task_id, goal.org_id)
    if task["kind"] != "goal_step" or task["brief_id"] != brief_id:
        raise unavailable()
    return task, step


def _reason(reason):
    reason = reason.strip()
    if not reason or len(reason) > 1000 or SECRET.search(reason):
        raise HTTPException(422, "请填写不含凭据的操作理由")
    return reason


def intervene(tx, write, brief_id, task_id, action, reason, executor_id=None):
    task, step = _task(tx, write, brief_id, task_id)
    actor = write.actor
    reason = _reason(reason)
    command = Command.prepare(actor, write.command_id, "goal.control", [
        brief_id, task_id, action, reason, executor_id, write.expected_version, write.preview,
    ])
    if command.replay(tx):
        return
    expect_version(task["version"], write.expected_version)
    if action in ("resume", "reassign") and questions.scope_pending(tx, [task_id]):
        raise HTTPException(409, "任务范围有变化，请重新确认目标")
    if action == "reassign":
        if not executor_id or executor_id == task["executor_id"]:
            raise HTTPException(422, "请选择另一名已获批准的智能体")
        candidate = task | {"executor_id": executor_id}
        handoff.require_access(tx, candidate)
        questions.close(tx, [task_id])
        control.reassign(tx, actor, task_id, executor_id, task["responsible_id"], reason)
    elif action in ("pause", "resume", "cancel"):
        if action == "cancel":
            questions.close(tx, [task_id])
        control.control(tx, actor, task_id, action, reason)
    else:
        raise HTTPException(422, "操作不可用")
    if action in ("resume", "reassign"):
        if dispatch.inputs(tx, task_id) is None:
            tx.execute("UPDATE tasks SET state='waiting' WHERE id=%s AND state='ready'", (task_id,))
        else:
            dispatch.wake(tx, task_id)
    command.record(tx, task_id, task["version"]+1, {"plan": str(step["plan_id"])})


def add_evidence(tx, write, brief_id, task_id, source_id: UUID, reason: str):
    task, step = _task(tx, write, brief_id, task_id)
    reason = _reason(reason)
    if source_id not in step["source_ids"]:
        raise unavailable()
    command = Command.prepare(write.actor, write.command_id, "goal.evidence",
                              [task_id, source_id, reason, write.expected_version, write.preview])
    if command.replay(tx):
        return
    expect_version(task["version"], write.expected_version)
    if task["state"] == "cancelled":
        raise HTTPException(409, "已取消的任务不能自动重启")
    key = replan.enqueue(tx, task_id, reason, keys=(step["key"],), source_id=source_id)
    if not key:
        raise unavailable()
    command.record(tx, key, 1, {"plan": str(step["plan_id"])})


def review_evidence(tx, write, brief_id, trigger_id):
    goal = goal_for(tx, write.actor, brief_id, manage=True)
    service._require_preview(tx, write, goal.project_id)
    command = Command.prepare(write.actor, write.command_id, "goal.review_evidence",
                              [brief_id, trigger_id, write.expected_version, write.preview])
    if command.replay(tx):
        return
    key = replan.review_displaced(tx, goal.baseline_id, trigger_id, write.expected_version)
    command.record(tx, key, 1, {"original": str(trigger_id)})
