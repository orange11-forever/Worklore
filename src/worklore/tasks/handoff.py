"""Durable offers and revocable execution leases shared by workers and preparation."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.policy import effective_allowance, project_scope
from worklore.identity.session import lock_organization
from worklore.tasks import events
from worklore.tasks.graph import ROLES, TOOLS, candidates, current_baseline

RUN_LIMIT = timedelta(minutes=10)
LEASE_TTL = timedelta(seconds=60)
WORKER_KINDS = ("implement", "prepare_checks", "verify", "goal_step")


@dataclass(frozen=True)
class Handoff:
    id: UUID
    task_id: UUID
    version: int


@dataclass(frozen=True)
class Lease:
    task_id: UUID
    attempt: int
    epoch: int
    executor_id: UUID
    expires_at: datetime
    org_id: UUID
    kind: str = ""


def clock(tx: Tx) -> datetime:
    # now() would include time spent waiting on another worker's transaction.
    return tx.execute("SELECT clock_timestamp() AS ts").fetchone()["ts"]


def locked(tx: Tx, task_id: UUID, org_id: UUID | None = None) -> dict:
    if org_id is None:
        row = tx.execute("SELECT org_id FROM tasks WHERE id=%s", (task_id,)).fetchone()
        if not row:
            raise HTTPException(404, "任务不可用")
        org_id = row["org_id"]
    lock_organization(tx, org_id)
    row = tx.execute(
        """SELECT t.*,p.tool_call_limit AS project_limit FROM tasks t JOIN projects p ON p.id=t.project_id
           WHERE t.id=%s AND t.org_id=%s FOR NO KEY UPDATE OF t FOR SHARE OF p""", (task_id, org_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "任务不可用")
    return row


def tools(task: dict) -> set[str]:
    if task["kind"] == "goal_step":
        return {"project_read"}
    if task["kind"] == "personal":
        return {"personal_model"}
    return TOOLS[ROLES.get(task["kind"], "coordinator")]


def remaining(task: dict) -> int:
    return max(0, min(task["tool_limit"], task["project_limit"]) - task["tools_used"])


def require_access(tx: Tx, task: dict) -> None:
    org, project = task["org_id"], task["project_id"]
    executor, human = task["executor_id"], task["responsible_id"]
    project_scope(tx, org, human, project, "share")
    if task["kind"] == "goal_step":
        from worklore.goals.dispatch import require_step
        require_step(tx, task)
        return
    if task["kind"] == "personal":
        # T03 spends the grant and checks the exact signed read receipt on
        # both sides of the call. This check never spends the allowance again.
        grants = tx.execute(
            """SELECT g.decision,g.revoked_at IS NULL AND g.expires_at>clock_timestamp() AS active
               FROM private_grants g JOIN actors a ON a.id=g.assistant_id AND a.org_id=g.org_id
               WHERE g.org_id=%s AND g.project_id=%s AND g.owner_id=%s AND g.assistant_id=%s
                 AND g.draft_id=%s AND a.kind='personal' AND a.owner_id=g.owner_id AND a.enabled
               ORDER BY g.created_at DESC,g.id FOR SHARE OF a,g""",
            (org, project, human, executor, task["resource_id"]),
        ).fetchall()
        effective_allowance(grants, task["project_limit"], retry=True)
        return
    if task["baseline_id"]:
        current_baseline(tx, task["baseline_id"])
        # An agent may hold multiple roles. A grant never removes the
        # requirement that the developer and independent tester be distinct.
        if tx.execute(
            """SELECT 1 FROM tasks WHERE baseline_id=%s AND executor_id=%s AND
                 ((%s='implement' AND kind IN ('prepare_checks','verify'))
                  OR (%s IN ('prepare_checks','verify') AND kind='implement'))""",
            (task["baseline_id"], executor, task["kind"], task["kind"]),
        ).fetchone():
            raise HTTPException(403, "实现和验证须由不同智能体承担")
    role = ROLES.get(task["kind"], "coordinator")
    if executor not in {a.id for a in candidates(tx, project, role)}:
        raise HTTPException(403, "执行者缺少项目授权或工具")


def finish_run(tx: Tx, task: dict, outcome: str, output_id: UUID | None = None) -> None:
    tx.execute(
        """UPDATE task_runs SET ended_at=clock_timestamp(),outcome=%s,output_id=%s
           WHERE task_id=%s AND epoch=%s AND (ended_at IS NULL OR outcome='budget')""",
        (outcome, output_id, task["id"], task["epoch"]),
    )
    tx.execute("UPDATE handoffs SET closed_at=clock_timestamp() WHERE task_id=%s AND closed_at IS NULL",
               (task["id"],))


def stop(tx: Tx, task: dict, state: str, actor_id: UUID, reason: str, *, outcome: str | None = None) -> None:
    """End an attempt while preserving the dependency gate across human interventions."""
    finish_run(tx, task, outcome or state)
    tx.execute(
        """UPDATE tasks SET state=%s,reason=%s,version=version+1,stop_code=%s,
                  lease_expires_at=CASE WHEN %s='budget' THEN lease_expires_at END,
                  resume_state=COALESCE(resume_state,CASE WHEN state IN ('waiting','blocked') THEN state ELSE 'ready' END),
                  resume_reason=CASE WHEN state IN ('waiting','blocked') THEN reason ELSE resume_reason END
           WHERE id=%s""", (state, reason, outcome or state, outcome or state, task["id"]),
    )
    recipient = None
    if state == "reassign":
        owner = tx.execute(
            """SELECT actor_id FROM project_role_assignments WHERE project_id=%s AND role='owner'
               ORDER BY actor_id LIMIT 1""", (task["project_id"],),
        ).fetchone()
        recipient = owner["actor_id"] if owner else task["responsible_id"]
    events.record(tx, task["id"], state, actor_id, reason, recipient_id=recipient)
    if task["kind"] == "goal_step" and state in ("paused", "blocked", "reassign"):
        from worklore.goals.dispatch import internal_stopped
        internal_stopped(tx, task, reason)


def authorized(tx: Tx, task: dict) -> bool:
    """Commit a revoked grant as a state transition instead of raising and rolling it back."""
    try:
        require_access(tx, task)
    except HTTPException as exc:
        state = "reassign" if task["baseline_id"] and exc.status_code != 409 else "paused"
        stop(tx, task, state, task["executor_id"], "当前授权或基线已失效", outcome="authorization_changed")
        if task["kind"] == "goal_step":
            from worklore.goals.dispatch import lost_access
            lost_access(tx, task)
        return False
    return True


def _valid_inputs(tx: Tx, task: dict, inputs: list[UUID]) -> bool:
    if task["kind"] == "goal_step":
        from worklore.goals.dispatch import inputs as expected
        return tuple(inputs) == expected(tx, task["id"])
    refs = tx.execute("SELECT kind,state,output_id FROM tasks WHERE baseline_id=%s", (task["baseline_id"],))
    rows = list(refs)
    available = {row["output_id"] for row in rows if row["output_id"]} | {task["baseline_id"]}
    done = {row["kind"] for row in rows if row["state"] == "done" and row["output_id"]}
    return set(inputs) <= available and set(task["depends_on"]) <= done


def offer(tx: Tx, task_id: UUID, target: UUID, inputs: list[UUID], *,
          sender_id: UUID | None = None) -> Handoff | None:
    task = locked(tx, task_id)
    if task["kind"] not in WORKER_KINDS or target != task["executor_id"]:
        return None
    if task["state"] not in ("ready", "offered", "running") or not authorized(tx, task):
        return None
    sender_id = sender_id or task["responsible_id"]
    if task["kind"] == "goal_step":
        if sender_id != task["responsible_id"]:
            raise HTTPException(403, "只能由任务责任人发出交接")
        if task["state"] == "ready":
            from worklore.goals.dispatch import bind
            bind(tx, task, inputs)
    elif sender_id != task["responsible_id"]:
        sources = tx.execute(
            "SELECT kind FROM tasks WHERE baseline_id=%s AND executor_id=%s",
            (task["baseline_id"], sender_id),
        ).fetchall()
        if not sources and sender_id not in {a.id for a in candidates(tx, task["project_id"], "coordinator")}:
            project_scope(tx, task["org_id"], sender_id, task["project_id"], "manage_members")
        elif sources and not any(sender_id == a.id for s in sources
                     for a in candidates(tx, task["project_id"], ROLES[s["kind"]])):
            raise HTTPException(403, "交接方未获授权")
    if not _valid_inputs(tx, task, inputs):
        raise HTTPException(409, "输入版本无效或依赖尚未完成")
    if task["state"] != "ready":
        prior = tx.execute(
            """SELECT id,task_id,version FROM handoffs WHERE task_id=%s AND target_id=%s AND sender_id=%s
               AND inputs=%s::uuid[] AND closed_at IS NULL""", (task_id, target, sender_id, inputs),
        ).fetchone()
        return Handoff(**prior) if prior else None
    row = tx.execute(
        """INSERT INTO handoffs (org_id,task_id,version,sender_id,responsible_id,target_id,baseline_id,
                   inputs,tools,remaining) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING id,task_id,version""",
        (task["org_id"], task_id, task["version"]+1, sender_id, task["responsible_id"], target,
         task["baseline_id"], inputs, sorted(tools(task)), remaining(task)),
    ).fetchone()
    tx.execute("UPDATE tasks SET state='offered',version=version+1,reason=NULL WHERE id=%s", (task_id,))
    events.record(tx, task_id, "offered", sender_id, recipient_id=target)
    return Handoff(**row)


def start(tx: Tx, task: dict, *, handoff_id: UUID | None = None) -> Lease:
    now = clock(tx)
    started = task["started_at"] if task["state"] == "running" else now
    expiry = min(now + LEASE_TTL, started + RUN_LIMIT) if handoff_id else started + RUN_LIMIT
    if task["state"] == "running":
        tx.execute(
            """UPDATE task_runs SET ended_at=clock_timestamp(),outcome='expired'
               WHERE task_id=%s AND epoch=%s AND ended_at IS NULL""", (task["id"], task["epoch"]),
        )
    row = tx.execute(
        """UPDATE tasks SET state='running',reason=NULL,stop_code=NULL,attempt=attempt+1,epoch=epoch+1,version=version+1,
                  started_at=%s,lease_expires_at=%s,resume_state=NULL,resume_reason=NULL
           WHERE id=%s RETURNING id AS task_id,attempt,epoch,executor_id,lease_expires_at AS expires_at,org_id""",
        (started, expiry, task["id"]),
    ).fetchone()
    tx.execute(
        """INSERT INTO task_runs (task_id,org_id,epoch,attempt,executor_id,handoff_id,started_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (row["task_id"], row["org_id"], row["epoch"], row["attempt"], row["executor_id"], handoff_id, started),
    )
    events.record(tx, task["id"], "claimed", row["executor_id"])
    return Lease(**row, kind=task["kind"])


def _receive(tx: Tx, handoff_id: UUID, actor: Actor) -> tuple[dict, dict] | None:
    if actor.kind != "org_agent":
        return None
    lock_organization(tx, actor.org_id)
    job = tx.execute(
        """SELECT * FROM handoffs WHERE id=%s AND org_id=%s AND target_id=%s AND closed_at IS NULL""",
        (handoff_id, actor.org_id, actor.id),
    ).fetchone()
    if not job:
        return None
    task = locked(tx, job["task_id"], actor.org_id)
    if task["state"] not in {"offered", "running"} or task["executor_id"] != actor.id:
        return None
    if not authorized(tx, task):
        return None
    if task["state"] == "offered" and job["expires_at"] <= clock(tx):
        if task["kind"] == "goal_step":
            from worklore.goals.dispatch import expired
            expired(tx, task)
            return None
        coordinators = candidates(tx, task["project_id"], "coordinator")
        for agent in coordinators:
            events.record(tx, task["id"], "handoff_timeout", actor.id, recipient_id=agent.id)
        # Retry only with an independently eligible teammate. Never grant a
        # project role, replace the responsible human, or cycle between agents.
        if coordinators:
            prior = {h["target_id"] for h in tx.execute(
                "SELECT target_id FROM handoffs WHERE task_id=%s", (task["id"],))}
            for other in candidates(tx, task["project_id"], ROLES[task["kind"]]):
                if other.id in prior:
                    continue
                try:
                    require_access(tx, task | {"executor_id": other.id})
                except HTTPException:
                    continue
                if not _valid_inputs(tx, task, job["inputs"]):
                    break
                finish_run(tx, task, "expired")
                tx.execute("UPDATE tasks SET state='ready',executor_id=%s,version=version+1 WHERE id=%s",
                           (other.id, task["id"]))
                events.record(tx, task["id"], "reassigned", coordinators[0].id,
                              "交接超时，改派给同项目已授权执行者", recipient_id=other.id)
                offer(tx, task["id"], other.id, job["inputs"], sender_id=coordinators[0].id)
                return None
        stop(tx, task, "reassign", actor.id, "交接超时，请重新指派")
        return None
    if not _valid_inputs(tx, task, job["inputs"]):
        stop(tx, task, "paused", actor.id, "交接输入或依赖已变更")
        return None
    return task, job


def claim(tx: Tx, handoff_id: UUID, actor: Actor) -> Lease | None:
    received = _receive(tx, handoff_id, actor)
    if not received:
        return None
    task, job = received
    now = clock(tx)
    if task["state"] == "running":
        if task["started_at"] + RUN_LIMIT <= now:
            stop(tx, task, "paused", actor.id, "执行已达十分钟")
            return None
        if task["lease_expires_at"] > now:
            return None
    if not remaining(task):
        stop(tx, task, "paused", actor.id, "工具调用已达上限")
        return None
    tx.execute("UPDATE handoffs SET claimed_at=COALESCE(claimed_at,clock_timestamp()) WHERE id=%s", (job["id"],))
    return start(tx, task, handoff_id=handoff_id)


def reject(tx: Tx, handoff_id: UUID, actor: Actor, reason: str) -> bool:
    if not reason.strip():
        raise HTTPException(422, "请填写拒绝接手的原因")
    received = _receive(tx, handoff_id, actor)
    if not received or received[0]["state"] != "offered":
        return False
    task, _ = received
    events.record(tx, task["id"], "rejected", actor.id, reason.strip())
    stop(tx, task, "reassign", actor.id, reason.strip())
    return True


def live_task(tx: Tx, lease: Lease, now: datetime | None = None, *, completing=False) -> dict | None:
    task = locked(tx, lease.task_id, lease.org_id)
    # A refused additional reservation cannot revoke the already issued last permit.
    last = completing and task["state"] == "paused" and task["stop_code"] == "budget"
    if ((task["state"] != "running" and not last) or task["executor_id"] != lease.executor_id
            or task["epoch"] != lease.epoch or task["attempt"] != lease.attempt):
        return None
    if not authorized(tx, task):
        return None
    moment = now or clock(tx)
    if moment >= task["started_at"] + RUN_LIMIT:
        stop(tx, task, "paused", lease.executor_id, "执行已达十分钟")
        return None
    if moment >= task["lease_expires_at"]:
        return None
    return task


def current(tx: Tx, lease: Lease) -> bool:
    return live_task(tx, lease) is not None


def renew(tx: Tx, lease: Lease) -> Lease | None:
    # A final in-flight tool may still need its heartbeat. This never grants
    # another call, and the original run deadline remains authoritative.
    task = live_task(tx, lease, completing=True)
    if not task:
        return None
    expiry = min(clock(tx) + LEASE_TTL, task["started_at"] + RUN_LIMIT)
    tx.execute("UPDATE tasks SET lease_expires_at=%s WHERE id=%s", (expiry, lease.task_id))
    return replace(lease, expires_at=expiry)


def complete(tx: Tx, lease: Lease, output_id: UUID) -> bool:
    task = live_task(tx, lease, completing=True)
    if not task:
        # Only a real prior attempt can leave evidence. Re-delivery of its
        # already accepted result is neither a second success nor a late result.
        tx.execute(
            """INSERT INTO late_results (task_id,epoch,output_id)
               SELECT task_id,epoch,%s FROM task_runs WHERE task_id=%s AND epoch=%s AND org_id=%s
               AND executor_id=%s AND attempt=%s AND output_id IS DISTINCT FROM %s ON CONFLICT DO NOTHING""",
            (output_id, lease.task_id, lease.epoch, lease.org_id, lease.executor_id, lease.attempt, output_id),
        )
        return False
    finish_run(tx, task, "done", output_id)
    tx.execute(
        """UPDATE tasks SET state='done',version=version+1,reason=NULL,stop_code=NULL,output_id=%s,lease_expires_at=NULL
           WHERE id=%s""", (output_id, task["id"]),
    )
    events.record(tx, task["id"], "done", lease.executor_id)
    return True
