"""Read-only questions tied to a specific execution, never just a plan key."""
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.session import lock_organization
from worklore.sources.content import SECRET
from worklore.sources.sync import fragments
from worklore.tasks import events, handoff

from .plan import candidates
from .scope import digest, load_goal, unavailable


def _public(text: str) -> str:
    if SECRET.search(text):
        raise ValueError("求证内容不可包含凭据或控制字符")
    return text


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000), AfterValidator(_public)]
Positive = Annotated[int, Field(strict=True, ge=1)]


class Gap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_id: Positive
    fact: Annotated[Text, Field(max_length=128)]
    question: Text
    refs: list[UUID] = Field(max_length=501)
    candidates: list[UUID] = Field(max_length=32)
    impact: Text
    share_ref: UUID | None = None


class Span(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    first: Positive
    last: Positive


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conclusion: Text
    refs: list[UUID] = Field(max_length=501)
    unresolved: list[Text] = Field(max_length=12)
    conflict: bool = Field(default=False, strict=True)
    spans: list[Span] = Field(default_factory=list, max_length=64)


def _cycle(tx, baseline, requester, target):
    return tx.execute(
        """WITH RECURSIVE chain(actor) AS (
            SELECT %s::uuid UNION
            SELECT r.executor_id FROM chain c JOIN goal_questions q ON c.actor=q.requester_id
            JOIN goal_replies r ON r.question_id=q.id
            JOIN tasks t ON t.id=r.task_id
            WHERE q.baseline_id=%s AND q.status='peer' AND r.reply IS NULL AND t.state!='cancelled'
        ) SELECT 1 FROM chain WHERE actor=%s""", (target, baseline, requester),
    ).fetchone() is not None


def _reviewers(tx, task_id):
    """A peer contributes to the work all downstream verifiers must judge."""
    return {row["actor_id"] for row in tx.execute(
        """WITH RECURSIVE downstream(plan_id,key) AS (
               SELECT s.plan_id,s.key FROM goal_steps s JOIN goal_plans p ON p.id=s.plan_id
               WHERE s.task_id=%s AND p.is_current
               UNION
               SELECT e.plan_id,e.step_key FROM downstream d JOIN goal_edges e
                 ON e.plan_id=d.plan_id AND e.requires_key=d.key
           ) SELECT a.actor_id FROM downstream d JOIN goal_steps s USING(plan_id,key)
             JOIN task_assignees a ON a.task_id=s.task_id WHERE s.operation='challenge'""", (task_id,))}


def _schedule(tx, goal, task, qid, gap, sources, turn):
    from .dispatch import create_internal

    pool = {a.actor_id for a in candidates(tx, goal, "investigate")
            if set(sources) <= set(a.source_ids)} - _reviewers(tx, task["id"])
    for target in gap.candidates:
        if target not in pool or _cycle(tx, goal.baseline_id, task["executor_id"], target):
            continue
        job = create_internal(tx, goal.baseline_id, "reply", qid, target,
                              task["responsible_id"], sources, [gap.check_id])
        tx.execute(
            """INSERT INTO goal_replies(question_id,round,task_id,executor_id)
               VALUES (%s,%s,%s,%s)""", (qid, turn, job, target))
        return True
    return False


def ask(tx: Tx, lease: handoff.Lease, gap: Gap) -> UUID:
    from . import decisions, dispatch

    lock_organization(tx, lease.org_id)
    fingerprint = digest(sorted(set(gap.refs)))
    existing = tx.execute(
        """SELECT q.*,d.question_id AS decision,d.choice FROM goal_questions q
           JOIN tasks t ON t.id=q.task_id AND t.baseline_id=q.baseline_id
           LEFT JOIN goal_decisions d ON d.question_id=q.id
           WHERE t.org_id=%s AND q.task_id=%s AND q.check_id=%s AND q.fact=%s AND q.source_digest=%s""",
        (lease.org_id, lease.task_id, gap.check_id, gap.fact, fingerprint),
    ).fetchone()
    if (existing and existing["requester_id"] == lease.executor_id
            and existing["epoch"] == lease.epoch and existing["status"] != "closed"):
        return existing["id"]
    task = handoff.live_task(tx, lease)
    if not task or (existing and (existing["status"] != "closed" or existing["choice"])) or waiting(tx, lease.task_id):
        raise HTTPException(409, "求证已处理或任务已变化")
    goal = dispatch.authorized_goal(tx, task)
    step = tx.execute(
        "SELECT * FROM goal_executions WHERE task_id=%s AND internal_id IS NULL", (lease.task_id,),
    ).fetchone()
    if (not step or gap.check_id not in step["check_ids"] or not set(gap.refs) <= set(step["source_ids"])
            or len(set(gap.refs)) != len(gap.refs)
            or gap.share_ref and gap.share_ref not in gap.refs):
        raise HTTPException(422, "求证超出了本次调查范围")
    payload = Jsonb(gap.model_dump(mode="json"))
    turn = 1
    if existing:
        # Reassignment keeps the task id. Fence old forms/leases and charge even
        # cancelled rounds against the same two-round allowance.
        qid = existing["id"]
        tx.execute("""UPDATE goal_questions SET requester_id=%s,epoch=%s,gap=%s,
                      status='peer',version=version+1 WHERE id=%s""", (lease.executor_id, lease.epoch, payload, qid))
        turn = tx.execute("SELECT coalesce(max(round),0)+1 AS n FROM goal_replies WHERE question_id=%s",
                          (qid,)).fetchone()["n"]
    else:
        qid = tx.execute(
            """INSERT INTO goal_questions(baseline_id,task_id,requester_id,epoch,check_id,fact,
                                          source_digest,gap,status)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'peer') RETURNING id""",
            (goal.baseline_id, lease.task_id, lease.executor_id, lease.epoch, gap.check_id, gap.fact,
             fingerprint, payload),
        ).fetchone()["id"]
    handoff.finish_run(tx, task, "waiting")
    tx.execute("""UPDATE tasks SET state='waiting',version=version+1,lease_expires_at=NULL,
                  reason='等待求证',stop_code=NULL WHERE id=%s""", (lease.task_id,))
    events.record(tx, lease.task_id, "waiting", lease.executor_id, "等待求证")
    if (gap.share_ref or turn > 2 or (existing and existing["decision"])
            or not _schedule(tx, goal, task, qid, gap, step["source_ids"], turn)):
        decisions.escalate(tx, goal, qid, gap)
    return qid


def waiting(tx, task_id):
    return bool(tx.execute(
        """SELECT 1 FROM goal_questions WHERE task_id=%s AND status IN
           ('peer','needs_human','change_scope')""", (task_id,)).fetchone())


def _pending(tx, task):
    row = tx.execute(
        """SELECT q.*,r.round,r.id AS reply_id,e.source_ids,t.responsible_id,t.org_id
           FROM goal_replies r JOIN goal_questions q ON q.id=r.question_id
           JOIN goal_executions e ON e.task_id=r.task_id AND e.internal_id=q.id
           JOIN tasks t ON t.id=q.task_id AND t.executor_id=q.requester_id
           JOIN goal_executions parent ON parent.task_id=t.id AND parent.source_ids=e.source_ids
           JOIN goal_plans p ON p.baseline_id=q.baseline_id AND p.is_current
           JOIN goal_steps s ON s.plan_id=p.id AND s.task_id=t.id
           WHERE r.task_id=%s AND r.executor_id=%s AND q.baseline_id=%s AND t.org_id=%s
             AND t.state IN ('waiting','paused') AND q.status='peer' AND r.reply IS NULL AND e.operation='reply'
             AND e.baseline_id=q.baseline_id AND e.check_ids=ARRAY[q.check_id]
             AND r.round=(SELECT max(round) FROM goal_replies WHERE question_id=q.id)""",
        (task["id"], task["executor_id"], task["baseline_id"], task["org_id"]),
    ).fetchone()
    if not row:
        raise unavailable()
    actor = Actor(row["requester_id"], task["org_id"], "org_agent", None)
    goal = load_goal(tx, actor, row["baseline_id"], strict_agents=False)
    if (actor.id not in goal.agents or task["executor_id"] not in goal.agents
            or task["executor_id"] in _reviewers(tx, row["task_id"])):
        raise unavailable()
    return row, goal


def check_reply(tx, task):
    _pending(tx, task)


def unavailable_reply(tx, task_id):
    """Called after a failed handoff. Never forward the former peer's output."""
    from . import decisions

    row = tx.execute(
        """SELECT q.*,t.org_id FROM goal_replies r JOIN goal_questions q ON q.id=r.question_id
           JOIN tasks t ON t.id=q.task_id AND t.executor_id=q.requester_id
           JOIN goal_plans p ON p.baseline_id=q.baseline_id AND p.is_current
           JOIN goal_steps s ON s.plan_id=p.id AND s.task_id=t.id
           WHERE r.task_id=%s AND r.reply IS NULL AND q.status='peer' AND t.state IN ('waiting','paused')
             AND r.round=(SELECT max(round) FROM goal_replies WHERE question_id=q.id)""",
        (task_id,)).fetchone()
    if not row:
        return
    requester = Actor(row["requester_id"], row["org_id"], "org_agent", None)
    try:
        goal = load_goal(tx, requester, row["baseline_id"], strict_agents=False)
        decisions.escalate(tx, goal, row["id"], Gap.model_validate(row["gap"]))
    except HTTPException:
        # The baseline or requester may have been revoked at the same time.
        return


def reply_context(tx, task):
    row, goal = _pending(tx, task)
    gap = row["gap"]
    previous = tx.execute(
        """SELECT r.reply FROM goal_replies r JOIN task_runs run ON run.task_id=%s AND run.epoch=%s
           WHERE r.question_id=%s AND r.round=1 AND r.executor_id=ANY(%s) AND r.answered_at>=run.started_at""",
        (row["task_id"], row["epoch"], row["id"], list(goal.agents))).fetchone()
    return {k: gap[k] for k in ("question", "check_id", "impact", "fact", "refs")} | {
        "round": row["round"], "unresolved": previous["reply"]["unresolved"] if previous else []}


def answer(tx: Tx, lease: handoff.Lease, question_id: UUID, reply: Reply) -> str:
    from . import decisions, dispatch

    task = handoff.live_task(tx, lease, completing=True)
    if not task:
        if tx.execute("SELECT 1 FROM goal_replies WHERE task_id=%s AND question_id=%s AND reply IS NULL",
                      (lease.task_id, question_id)).fetchone():
            handoff.complete(tx, lease, uuid4())  # preserve late delivery without accepting its contents
        return "stale"
    row, goal = _pending(tx, task)
    if row["id"] != question_id:
        return "stale"
    if len(set(reply.refs)) != len(reply.refs) or not set(reply.refs) <= set(row["source_ids"]):
        raise HTTPException(422, "答复没有有效依据")
    refs = {ref.id: ref for ref in goal.refs}
    for span in reply.spans:
        if span.id not in reply.refs:
            raise HTTPException(422, "行号与答复来源不匹配")
        fragments(tx, Actor(lease.executor_id, lease.org_id, "org_agent", None),
                  refs[span.id], span.first, span.last)
    if not handoff.complete(tx, lease, row["reply_id"]):
        return "stale"
    tx.execute("UPDATE goal_replies SET reply=%s,answered_at=clock_timestamp() WHERE id=%s",
               (Jsonb(reply.model_dump(mode="json")), row["reply_id"]))
    covered = {span.id for span in reply.spans}
    if reply.refs and set(reply.refs) == covered and not reply.unresolved and not reply.conflict:
        tx.execute("UPDATE goal_questions SET status='resolved',version=version+1 WHERE id=%s", (question_id,))
        dispatch.wake(tx, row["task_id"])
        return "resolved"
    gap = Gap.model_validate(row["gap"])
    waiter = tx.execute("SELECT * FROM tasks WHERE id=%s", (row["task_id"],)).fetchone()
    if (not reply.conflict and row["round"] == 1
            and _schedule(tx, goal, waiter, question_id, gap, row["source_ids"], 2)):
        return "follow_up"
    decisions.escalate(tx, goal, question_id, gap)
    return "needs_human"


def context(tx, task_id):
    from .decisions import decision_body

    rows = tx.execute(
        """SELECT q.*,t.org_id,t.executor_id,r.reply,r.executor_id AS peer,r.id AS reply_id,
                  d.choice,d.evidence_id,d.actor_id,d.grant_digest FROM goal_questions q
           JOIN tasks t ON t.id=q.task_id
           LEFT JOIN goal_decisions d ON d.question_id=q.id
           LEFT JOIN goal_replies r ON r.question_id=q.id AND r.answered_at IS NOT NULL
             AND r.round=(SELECT max(round) FROM goal_replies WHERE question_id=q.id)
           WHERE q.task_id=%s AND q.status='resolved' ORDER BY q.created_at,q.id""", (task_id,))
    results = []
    for row in rows.fetchall():
        reader = Actor(row["executor_id"], row["org_id"], "org_agent", None)
        goal = load_goal(tx, reader, row["baseline_id"], strict_agents=False)
        if row["requester_id"] not in goal.agents or reader.id not in goal.agents:
            raise unavailable()
        item = {key: row["gap"][key] for key in ("question", "fact", "check_id")}
        if row["choice"]:
            evidence = str(row["evidence_id"])
            item.update(kind="decision", id=evidence, refs=[evidence], spans=[],
                        conclusion=decision_body(tx, goal, row))
        else:
            if row["peer"] not in goal.agents:
                raise unavailable()
            item.update(kind="peer", id=str(row["reply_id"]),
                        **{key: row["reply"][key] for key in ("conclusion", "refs", "spans")})
        results.append(item)
    return results


def input_ids(tx, task_id):
    return tuple(UUID(item["id"]) for item in context(tx, task_id))


def scope_pending(tx, task_ids):
    return bool(tx.execute(
        "SELECT 1 FROM goal_questions WHERE task_id=ANY(%s) AND status='change_scope' LIMIT 1",
        (task_ids,)).fetchone())


def close(tx, task_ids, *, superseded_baseline=None):
    # A scope decision outlives reassignment and cancellation of its task.
    if superseded_baseline is not None:
        tx.execute("""UPDATE goal_questions SET status='closed',version=version+1
                      WHERE baseline_id=%s AND status='change_scope'""", (superseded_baseline,))
    if not task_ids:
        return
    jobs = tx.execute(
        """SELECT t.* FROM tasks t JOIN goal_replies r ON r.task_id=t.id
           JOIN goal_questions q ON q.id=r.question_id WHERE q.task_id=ANY(%s)
           AND r.reply IS NULL AND t.state NOT IN ('done','cancelled') ORDER BY t.id FOR UPDATE OF t""",
        (task_ids,)).fetchall()
    for job in jobs:
        handoff.stop(tx, job, "cancelled", job["responsible_id"], "原任务已更换")
    tx.execute("""UPDATE goal_questions SET status='closed',version=version+1
                  WHERE task_id=ANY(%s) AND status IN ('peer','needs_human')""", (task_ids,))
