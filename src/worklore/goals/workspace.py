"""Authorized read models for the workspace and its current task graph."""
from fastapi import HTTPException

from worklore.tasks.graph import STATES

from . import decisions, dispatch, history, plan
from .scope import load_goal

LABELS = {"investigate": "调查", "synthesize": "汇总", "challenge": "独立核对"}


def panel(tx, actor, brief, manager):
    base = tx.execute(
        "SELECT id FROM baselines WHERE brief_id=%s AND version=%s",
        (brief["id"], brief["baseline_version"]),
    ).fetchone()
    if not base:
        return {}
    try:
        goal = load_goal(tx, actor, base["id"], strict_agents=False)
    except HTTPException:
        return {"plan_unavailable": True}
    current = tx.execute(
        "SELECT * FROM goal_plans WHERE baseline_id=%s AND is_current", (base["id"],),
    ).fetchone()
    context = {"baseline_id": base["id"], "active_plan": current, "states": STATES, "operations": LABELS}
    if not current:
        policy = tx.execute("SELECT policy FROM goal_scopes WHERE baseline_id=%s", (base["id"],)).fetchone()["policy"]
        testers = plan.candidates(tx, goal, "challenge")
        coordinators = plan.candidates(tx, goal, "synthesize")
        if not any(a.actor_id != b.actor_id for a in testers for b in coordinators):
            context["plan_blocker"] = "需要分别授权协调和独立核对的智能体。请补充人员，再重新确认目标。"
        elif set(map(str, goal.agents)) != set(policy["agents"]):
            context["plan_blocker"] = "本版有智能体授权失效，请重新确认目标。"
        return context
    steps = {step.key: step for step in plan.steps(tx, current["id"])}
    rows = tx.execute(
        """SELECT s.key,s.reason AS assignment,s.operation,s.check_ids,s.source_ids,
               t.id,t.version,t.state,t.tools_used,t.tool_limit,t.executor_id,t.reason,
               owner.display_name AS owner,a.display_name AS executor,e.generation,f.summary,f.refs,f.verdict
           FROM goal_steps s JOIN tasks t ON t.id=s.task_id JOIN goal_executions e ON e.task_id=t.id
           JOIN actors a ON a.id=t.executor_id JOIN actors owner ON owner.id=t.responsible_id
           LEFT JOIN goal_findings f ON f.task_id=t.id AND t.output_id=f.id
           WHERE s.plan_id=%s ORDER BY e.created_at,s.key""", (current["id"],),
    ).fetchall()
    timeline = history.timeline(tx, actor, brief["id"])
    pools = {op: {c.actor_id for c in plan.candidates(tx, goal, op)} for op in LABELS} if manager else {}
    refs = {ref.id: ref for ref in goal.refs}
    for row in rows:
        step = steps[row["key"]]
        row["purpose"] = step.purpose
        row["requires"] = [steps[key].purpose for key in step.requires]
        row["sources"] = [refs[key] for key in row["source_ids"]]
        row["candidates"] = set()
        for candidate in pools.get(step.operation, set()) - {row["executor_id"]}:
            try:
                dispatch._independent(tx, {"plan_id": current["id"], **row}, candidate)
            except HTTPException:
                continue
            row["candidates"].add(candidate)
        if not timeline:
            row["summary"] = None
        row["citations"] = [refs[key] for key in row["refs"] or () if key in refs]
    done = sum(t["state"] == "done" for t in rows)
    active = [t for t in rows if t["state"] in ("running","ready","offered")]
    blocked = tx.execute(
        """SELECT reason,block_reason,state FROM goal_triggers
           WHERE baseline_id=%s AND state IN ('blocked','pending') ORDER BY created_at""", (base["id"],),
    ).fetchall()
    if not timeline:
        return {"plan_unavailable": True}
    verified = (bool(rows) and done == len(rows) and not blocked and bool(timeline)
                and all(t["verdict"] == "verified" for t in rows if t["operation"] == "challenge"))
    context.update(steps=rows, completed=done, active_steps=active, verified=verified, triggers=blocked,
                   timeline=timeline, goal_questions=decisions.for_goal(tx, actor, base["id"]))
    return context
