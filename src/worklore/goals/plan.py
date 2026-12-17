"""Read-only goal plans. Dependencies refer to logical keys, never task kinds."""
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from worklore.agents.registry import eligible_agents
from worklore.db import Tx
from worklore.identity.policy import project_scope
from worklore.identity.session import lock_organization

from .contracts import GoalContext
from .scope import digest, unavailable
from .service import evidence_stamp

Key = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$")]
ROLES = {"investigate": ("engineering", "testing", "coordinator"),
         "synthesize": ("coordinator",), "challenge": ("testing",)}


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: Key
    purpose: Text
    operation: Literal["investigate", "synthesize", "challenge"]
    requires: tuple[Key, ...]
    executor_id: UUID
    responsible_id: UUID
    source_ids: tuple[UUID, ...] = Field(min_length=1)
    check_ids: tuple[Annotated[int, Field(strict=True, ge=1)], ...] = Field(min_length=1)
    reason: Text


@dataclass(frozen=True)
class Candidate:
    actor_id: UUID
    generation: str
    source_ids: tuple[UUID, ...]
    capabilities: tuple[str, ...]
    workload: int


class InvalidPlan(ValueError):
    pass


def candidates(tx: Tx, goal: GoalContext, operation: str) -> tuple[Candidate, ...]:
    lock_organization(tx, goal.org_id)
    row = tx.execute(
        """SELECT s.policy FROM goal_scopes s JOIN briefs b ON b.id=s.brief_id
           JOIN baselines v ON v.id=s.baseline_id AND v.version=b.baseline_version
           WHERE s.baseline_id=%s AND s.scope_digest=%s AND s.project_id=%s AND s.org_id=%s""",
        (goal.baseline_id, goal.scope_digest, goal.project_id, goal.org_id),
    ).fetchone()
    if not row or digest(row["policy"]) != goal.scope_digest:
        raise unavailable()
    ids = tuple(ref.id for ref in goal.refs)
    if list(map(str, ids)) != row["policy"]["refs"]:
        raise unavailable()
    pool = {a.id: a for role in ROLES.get(operation, ())
            for a in eligible_agents(tx, goal.project_id, role) if a.id in goal.agents}
    result = []
    for key, actor in sorted(pool.items()):
        try:
            grant = evidence_stamp(tx, actor, goal.project_id, goal.refs)
        except HTTPException:
            continue
        if grant != row["policy"]["agents"].get(str(key)):
            continue
        count = tx.execute(
            """SELECT count(*) AS n FROM tasks WHERE executor_id=%s AND project_id=%s
               AND state NOT IN ('done','cancelled','approved')""", (key, goal.project_id),
        ).fetchone()["n"]
        result.append(Candidate(key, digest(grant), ids, tuple(sorted(grant["grants"])), count))
    return tuple(result)


def _graph(steps, checks):
    nodes = {s.key: s for s in steps}
    if not nodes or len(nodes) != len(steps):
        raise InvalidPlan("请给每个节点不同的编号")
    for step in steps:
        if not set(step.requires) <= nodes.keys():
            raise InvalidPlan("依赖指向未知节点")
        if not set(step.check_ids) <= checks:
            raise InvalidPlan("验收项编号超出范围")
        for values in (step.requires, step.source_ids, step.check_ids):
            if len(values) != len(set(values)):
                raise InvalidPlan("依赖、来源或验收项有重复")

    ancestors = {}
    while remaining := nodes.keys() - ancestors.keys():
        ready = sorted(k for k in remaining if set(nodes[k].requires) <= ancestors.keys())
        if not ready:
            raise InvalidPlan("计划存在循环依赖")
        for key in ready:
            deps = nodes[key].requires
            ancestors[key] = set(deps).union(*(ancestors[k] for k in deps))

    covered, used = set(), set()
    for review in steps:
        if review.operation != "challenge":
            continue
        upstream = [nodes[k] for k in ancestors[review.key]]
        if any(s.executor_id == review.executor_id and s.operation != "challenge" for s in upstream):
            raise InvalidPlan("独立核对者不能参与上游调查或汇总")
        for summary in upstream:
            if summary.operation != "synthesize":
                continue
            for key in ancestors[summary.key]:
                inquiry = nodes[key]
                if inquiry.operation != "investigate":
                    continue
                common = set(inquiry.check_ids).intersection(summary.check_ids, review.check_ids)
                covered.update(common)
                used.update((s.key, i) for i in common for s in (review, summary, inquiry))
    if covered != checks or any((s.key, i) not in used for s in steps for i in s.check_ids):
        raise InvalidPlan("每个节点和验收项都要在调查、汇总、独立核对的依赖路径中")
    return tuple(ancestors)


def validate(tx: Tx, goal: GoalContext, steps: tuple[Step, ...]) -> tuple[str, ...]:
    order = _graph(steps, set(range(1, len(goal.checks) + 1)))
    pools = {op: {c.actor_id: c for c in candidates(tx, goal, op)} for op in ROLES}
    for step in steps:
        agent = pools[step.operation].get(step.executor_id)
        if not agent or not set(step.source_ids) <= set(agent.source_ids):
            raise InvalidPlan("执行者或来源不在当前授权范围内")
    for key in sorted({step.responsible_id for step in steps}):
        try:
            project_scope(tx, goal.org_id, key, goal.project_id, "share")
        except HTTPException as exc:
            raise InvalidPlan("负责人没有项目分享权限") from exc
    return order


def steps(tx: Tx, plan_id: UUID) -> tuple[Step, ...]:
    rows = tx.execute(
        """SELECT s.*,ARRAY(SELECT requires_key FROM goal_edges e
            WHERE e.plan_id=s.plan_id AND e.step_key=s.key ORDER BY requires_key) AS requires
           FROM goal_steps s WHERE plan_id=%s ORDER BY s.key""", (plan_id,))
    return tuple(Step(**{k: row[k] for k in Step.model_fields}) for row in rows)


def store(tx: Tx, goal: GoalContext, steps: tuple[Step, ...], call_id: UUID,
          reason: str, parent_id: UUID | None = None) -> UUID:
    lock_organization(tx, goal.org_id)
    if not tx.execute("SELECT 1 FROM briefs WHERE id=%s AND baseline_version=%s FOR UPDATE",
                      (goal.brief_id, goal.version)).fetchone():
        raise unavailable()
    current = tx.execute("SELECT id,version FROM goal_plans WHERE baseline_id=%s AND is_current FOR UPDATE",
                         (goal.baseline_id,)).fetchone()
    if (current["id"] if current else None) != parent_id:
        raise HTTPException(409, "计划已经更新，请刷新")
    validate(tx, goal, steps)
    if current:
        tx.execute("UPDATE goal_plans SET is_current=false WHERE id=%s", (parent_id,))
    key = tx.execute(
        """INSERT INTO goal_plans(baseline_id,version,parent_id,reason,call_id,scope_digest)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
        (goal.baseline_id, current["version"]+1 if current else 1, parent_id, reason, call_id, goal.scope_digest),
    ).fetchone()["id"]
    with tx.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO goal_steps(plan_id,key,purpose,operation,executor_id,responsible_id,source_ids,
               check_ids,reason) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [(key, s.key, s.purpose, s.operation, s.executor_id, s.responsible_id, list(s.source_ids),
              list(s.check_ids), s.reason) for s in steps])
        cursor.executemany("INSERT INTO goal_edges(plan_id,step_key,requires_key) VALUES (%s,%s,%s)",
                           [(key, s.key, dep) for s in steps for dep in s.requires])
    return key
