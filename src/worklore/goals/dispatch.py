"""Bind stable project steps to revocable tasks without changing legacy task inputs."""
from uuid import UUID, uuid4

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.policy import project_scope

from . import plan
from .scope import digest, load_goal, unavailable


def _goal(tx, baseline_id):
    row = tx.execute("SELECT org_id,confirmed_by FROM baselines WHERE id=%s", (baseline_id,)).fetchone()
    if not row:
        raise unavailable()
    owner = Actor(row["confirmed_by"], row["org_id"], "human", None)
    return load_goal(tx, owner, baseline_id, strict_agents=False)


def authorized_goal(tx, task):
    actor = Actor(task["executor_id"], task["org_id"], "org_agent", None)
    return load_goal(tx, actor, task["baseline_id"], strict_agents=False)


def execution(tx, task_id):
    row = tx.execute("SELECT * FROM goal_executions WHERE task_id=%s", (task_id,)).fetchone()
    if not row:
        raise unavailable()
    return row


def _create(tx, goal, key, operation, executor, human, sources, checks, *, internal=None, prior=None, call=None):
    generation = tx.execute(
        "SELECT coalesce(max(generation),0)+1 AS n FROM goal_executions WHERE baseline_id=%s AND key=%s",
        (goal.baseline_id, key),
    ).fetchone()["n"]
    old = {}
    if prior:
        old = tx.execute(
            """SELECT t.* FROM tasks t JOIN goal_executions e ON e.task_id=t.id
               WHERE t.id=%s AND t.baseline_id=%s AND e.internal_id IS NULL FOR UPDATE OF t""",
            (prior, goal.baseline_id),
        ).fetchone()
        if not old:
            raise unavailable()
    task_id = tx.execute(
        """INSERT INTO tasks (org_id,project_id,brief_id,baseline_id,kind,executor_id,responsible_id,state,
                              tools_used,tool_limit,repair_count,plan_call_id)
           VALUES (%s,%s,%s,%s,'goal_step',%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (goal.org_id, goal.project_id, goal.brief_id, goal.baseline_id, executor, human,
         "ready" if internal else "waiting", old.get("tools_used", 0), old.get("tool_limit", 20),
         old.get("repair_count", 0), call),
    ).fetchone()["id"]
    tx.execute(
        """INSERT INTO goal_executions (task_id,baseline_id,key,generation,operation,source_ids,check_ids,internal_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (task_id, goal.baseline_id, key, generation, operation, list(sources), list(checks), internal),
    )
    return task_id


def activate(tx: Tx, plan_id: UUID, *, keep=None, redo=None) -> tuple[UUID, ...]:
    meta = tx.execute("SELECT * FROM goal_plans WHERE id=%s", (plan_id,)).fetchone()
    if not meta:
        raise unavailable()
    goal = _goal(tx, meta["baseline_id"])
    if not tx.execute("SELECT id FROM goal_plans WHERE id=%s AND is_current FOR UPDATE", (plan_id,)).fetchone():
        raise HTTPException(409, "计划已更新")
    existing = [r["task_id"] for r in tx.execute(
        "SELECT task_id FROM goal_steps WHERE plan_id=%s ORDER BY key", (plan_id,))]
    if existing and all(existing):
        return tuple(existing)
    if any(existing):
        raise HTTPException(409, "计划关联不完整")
    nodes = plan.steps(tx, plan_id)
    order = plan.validate(tx, goal, nodes)
    table = {n.key: n for n in nodes}
    result = {}
    for key in order:
        step = table[key]
        task_id = (keep or {}).get(key)
        if task_id is not None:
            if not tx.execute(
                """SELECT 1 FROM goal_steps s JOIN tasks t ON t.id=s.task_id WHERE s.plan_id=%s AND s.key=%s
                   AND t.id=%s AND t.baseline_id=%s AND t.executor_id=%s AND t.responsible_id=%s""",
                (meta["parent_id"], key, task_id, goal.baseline_id, step.executor_id, step.responsible_id),
            ).fetchone():
                raise unavailable()
        else:
            task_id = _create(tx, goal, key, step.operation, step.executor_id, step.responsible_id,
                              step.source_ids, step.check_ids, prior=(redo or {}).get(key), call=meta["call_id"])
        tx.execute("UPDATE goal_steps SET task_id=%s WHERE plan_id=%s AND key=%s", (task_id, plan_id, key))
        result[key] = task_id
    for task_id in result.values():
        wake(tx, task_id)
    return tuple(result[k] for k in sorted(result))


def create_internal(tx, baseline_id, operation, internal_id, executor_id, responsible_id, source_ids, check_ids):
    if operation not in ("reply", "replan") or not internal_id:
        raise unavailable()
    goal = _goal(tx, baseline_id)
    project_scope(tx, goal.org_id, responsible_id, goal.project_id, "share")
    if executor_id not in goal.agents or not set(source_ids) <= {r.id for r in goal.refs}:
        raise unavailable()
    return _create(tx, goal, f"@{operation}-{uuid4()}", operation, executor_id, responsible_id,
                   source_ids, check_ids, internal=internal_id)


def current_step(tx, task_id):
    row = tx.execute(
        """SELECT s.*,p.baseline_id,ARRAY(SELECT requires_key FROM goal_edges e
                  WHERE e.plan_id=s.plan_id AND e.step_key=s.key ORDER BY requires_key) AS requires
           FROM goal_steps s JOIN goal_plans p ON p.id=s.plan_id
           JOIN baselines v ON v.id=p.baseline_id JOIN briefs b ON b.id=v.brief_id
           WHERE s.task_id=%s AND p.is_current AND b.baseline_version=v.version
             AND b.workflow='project'""", (task_id,),
    ).fetchone()
    if not row:
        raise unavailable()
    return row


def predecessors(tx, task_id):
    return tx.execute(
        """SELECT s.key,t.id,t.state,t.output_id,f.summary,f.refs,f.verdict,f.check_ids
           FROM goal_steps child JOIN goal_plans p ON p.id=child.plan_id AND p.is_current
           JOIN goal_edges e ON e.plan_id=p.id AND e.step_key=child.key
           JOIN goal_steps s ON s.plan_id=e.plan_id AND s.key=e.requires_key
           JOIN tasks t ON t.id=s.task_id AND t.baseline_id=p.baseline_id
           LEFT JOIN goal_findings f ON f.task_id=t.id AND f.id=t.output_id
           WHERE child.task_id=%s ORDER BY s.key""", (task_id,),
    ).fetchall()


def inputs(tx: Tx, task_id: UUID) -> tuple[UUID, ...] | None:
    job = execution(tx, task_id)
    result = [job["baseline_id"], *job["source_ids"]]
    if job["internal_id"]:
        return (*result, job["internal_id"])
    from . import questions
    step = current_step(tx, task_id)
    if questions.waiting(tx, task_id):
        return None
    deps = predecessors(tx, task_id)
    if len(deps) != len(step["requires"]) or any(
        r["state"] != "done" or not r["output_id"] or r["verdict"] not in ("observed", "verified") for r in deps
    ):
        return None
    return (*result, *(r["output_id"] for r in deps), *(UUID(a["id"]) for a in require_provenance(tx, task_id)))


def wake(tx: Tx, task_id: UUID) -> None:
    row = tx.execute("SELECT state FROM tasks WHERE id=%s FOR UPDATE", (task_id,)).fetchone()
    if row and row["state"] == "waiting" and inputs(tx, task_id) is not None:
        tx.execute("""UPDATE tasks SET state='ready',stop_code=NULL,reason=NULL,version=version+1,
                         resume_state=NULL,resume_reason=NULL,started_at=NULL WHERE id=%s""", (task_id,))
        tx.execute("UPDATE goal_executions SET input_digest=NULL WHERE task_id=%s", (task_id,))


def advance(tx, task_id):
    for child in tx.execute(
        """SELECT c.task_id FROM goal_steps s JOIN goal_plans p ON p.id=s.plan_id AND p.is_current
           JOIN goal_edges e ON e.plan_id=s.plan_id AND e.requires_key=s.key
           JOIN goal_steps c ON c.plan_id=e.plan_id AND c.key=e.step_key
           WHERE s.task_id=%s ORDER BY c.task_id""", (task_id,),
    ):
        wake(tx, child["task_id"])


def _independent(tx, step, executor):
    # A replacement must stay independent of both current and past contributing identities.
    conflicts = tx.execute(
        """WITH RECURSIVE paths(consumer,provider) AS (
             SELECT step_key,requires_key FROM goal_edges WHERE plan_id=%s UNION
             SELECT p.consumer,e.requires_key FROM paths p JOIN goal_edges e
               ON e.step_key=p.provider WHERE e.plan_id=%s
           ) SELECT 1 FROM paths p JOIN goal_steps s ON s.plan_id=%s AND s.key IN (p.consumer,p.provider)
           JOIN task_assignees a ON a.task_id=s.task_id WHERE a.actor_id=%s AND (
             (%s='challenge' AND p.consumer=%s AND s.key=p.provider AND s.operation<>'challenge') OR
             (%s<>'challenge' AND p.provider=%s AND s.key=p.consumer AND s.operation='challenge')) LIMIT 1""",
        (step["plan_id"],)*3 + (executor, step["operation"],step["key"],step["operation"],step["key"]),
    ).fetchone()
    if step["operation"] == "challenge" and not conflicts:
        conflicts = tx.execute(
            """WITH RECURSIVE upstream(key) AS (
                   SELECT key FROM goal_steps WHERE plan_id=%s AND key=%s
                   UNION SELECT e.requires_key FROM upstream u JOIN goal_edges e ON e.step_key=u.key
                     WHERE e.plan_id=%s
               ) SELECT 1 FROM upstream u JOIN goal_steps s ON s.key=u.key AND s.plan_id=%s
                 JOIN goal_questions q ON q.task_id=s.task_id
                 JOIN goal_replies r ON r.question_id=q.id
                 WHERE r.executor_id=%s AND (r.reply IS NOT NULL OR q.status='peer') LIMIT 1""",
            (step["plan_id"], step["key"], step["plan_id"], step["plan_id"], executor),
        ).fetchone()
    if conflicts:
        raise HTTPException(403, "调查或汇总者不能核对自己的工作")


def require_provenance(tx, task_id):
    """Recheck every answer behind this generation, including inputs retained across edits."""
    from . import questions

    rows = tx.execute(
        """WITH RECURSIVE upstream(plan_id,key) AS (
             SELECT plan_id,key FROM goal_steps WHERE task_id=%s
             UNION SELECT e.plan_id,e.requires_key FROM upstream u
               JOIN goal_edges e ON e.plan_id=u.plan_id AND e.step_key=u.key
           ) SELECT DISTINCT s.task_id FROM upstream u JOIN goal_steps s USING(plan_id,key)
             JOIN goal_questions q ON q.task_id=s.task_id WHERE q.status='resolved'
             ORDER BY s.task_id""",
        (task_id,),
    ).fetchall()
    return [answer for row in rows for answer in questions.context(tx, row["task_id"])]


def require_step(tx: Tx, task: dict):
    job = execution(tx, task["id"])
    goal = authorized_goal(tx, task)
    if (job["baseline_id"] != goal.baseline_id or task["project_id"] != goal.project_id
            or not set(job["source_ids"]) <= {r.id for r in goal.refs}):
        raise unavailable()
    role = job["operation"]
    if role == "reply":
        from .questions import check_reply
        check_reply(tx, task)
    elif role == "replan":
        from .replan import check_task
        check_task(tx, task)
    else:
        row = current_step(tx, task["id"])
        if (row["key"] != job["key"] or row["operation"] != role or row["source_ids"] != job["source_ids"]
                or row["check_ids"] != job["check_ids"]):
            raise unavailable()
        valid = {c.actor_id for c in plan.candidates(tx, goal, role)}
        if task["executor_id"] not in valid:
            raise HTTPException(403, "执行者已不在本次批准范围内")
        _independent(tx, row, task["executor_id"])
        require_provenance(tx, task["id"])
    if task["state"] in ("running", "offered") and job["input_digest"]:
        refs = inputs(tx, task["id"])
        if refs is None or digest(list(refs)) != job["input_digest"]:
            raise HTTPException(409, "任务依据已变化")
    if not job["internal_id"]:
        return plan.Step(**{k: row[k] for k in plan.Step.model_fields})
    return None


def bind(tx, task, supplied):
    refs = inputs(tx, task["id"])
    if not refs or tuple(supplied) != refs:
        raise HTTPException(409, "交接与当前资料或依赖不匹配")
    tx.execute("UPDATE goal_executions SET input_digest=%s WHERE task_id=%s", (digest(list(refs)), task["id"]))


def close_baseline(tx, baseline_id):
    from worklore.tasks import handoff

    from . import questions, replan
    jobs = tx.execute(
        """SELECT id FROM tasks WHERE baseline_id=%s AND kind='goal_step'
           AND state NOT IN ('done','cancelled') ORDER BY id FOR UPDATE""", (baseline_id,),
    ).fetchall()
    questions.close(tx, [r["id"] for r in jobs], superseded_baseline=baseline_id)
    replan.close(tx, baseline_id)
    for row in jobs:
        task = handoff.locked(tx, row["id"])
        if task["state"] not in ("done","cancelled"):
            handoff.stop(tx, task, "cancelled", task["responsible_id"], "目标已更新", outcome="superseded")
    tx.execute("UPDATE goal_plans SET is_current=false WHERE baseline_id=%s", (baseline_id,))


def ready_inputs(tx, task_id):
    from worklore.tasks import handoff

    task = handoff.locked(tx, task_id)
    if task["state"] != "ready" or not handoff.authorized(tx, task):
        return None
    refs = inputs(tx, task_id)
    if not refs:
        handoff.stop(tx, task, "waiting", task["executor_id"], "等待上游依据或答复")
        return None
    return list(refs)


def internal_stopped(tx, task, reason):
    """A hidden peer job or plan change must never strand the visible request."""
    job = execution(tx, task["id"])
    if job["operation"] == "reply":
        from . import questions
        questions.unavailable_reply(tx, task["id"])
    elif job["operation"] == "replan":
        tx.execute("""UPDATE goal_triggers SET state='blocked',block_reason=%s
                      WHERE id=%s AND state='pending'""", (reason, job["internal_id"]))


def lost_access(tx, task):
    from . import questions, replan

    if execution(tx, task["id"])["internal_id"]:
        return
    questions.close(tx, [task["id"]])
    try:
        with tx.transaction():
            replan.enqueue(tx, task["id"], "执行者或任务授权失效，请检查替补人选")
    except HTTPException:
        # No current authorized coordinator or source. The original task stays on hold.
        return


def expired(tx, task):
    from worklore.tasks import handoff

    handoff.stop(tx, task, "reassign", task["executor_id"], "交接超时，等待重新指派")
    lost_access(tx, task)
