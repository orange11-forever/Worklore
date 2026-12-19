"""A fresh projection over the current baseline, never a cache of private excerpts."""

from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.session import lock_organization

from .scope import load_goal


def timeline(tx: Tx, actor: Actor, brief_id: UUID) -> list[dict]:
    lock_organization(tx, actor.org_id)
    row = tx.execute(
        """SELECT v.id FROM baselines v JOIN briefs b ON v.brief_id=b.id
                      AND v.version=b.baseline_version WHERE b.id=%s AND b.org_id=%s AND b.workflow='project'""",
        (brief_id, actor.org_id),
    ).fetchone()
    if not row:
        return []
    baseline = row["id"]
    try:
        goal = load_goal(tx, actor, baseline, strict_agents=False)
        from .dispatch import require_provenance

        for item in tx.execute(
            """SELECT task_id FROM goal_questions WHERE baseline_id=%s AND status='resolved'
               UNION SELECT task_id FROM goal_triggers WHERE baseline_id=%s AND state!='closed'""",
            (baseline, baseline),
        ).fetchall():
            require_provenance(tx, item["task_id"])
    except HTTPException:
        return []
    names = {"instruction": "需求原文", "share": "项目分享"}
    refs = {r.id: f"{names.get(r.kind, r.resource)} · {r.revision} · {r.digest[:8]}" for r in goal.refs}
    items = []
    for p in tx.execute(
        """SELECT p.*,c.keep,c.redo,c.add_keys,c.retire,c.estimated_calls,c.check_ids,
                             g.reason AS evidence,g.source_id,a.display_name
                      FROM goal_plans p JOIN model_calls m ON m.id=p.call_id JOIN actors a ON a.id=m.actor_id
                      LEFT JOIN goal_plan_changes c ON c.plan_id=p.id LEFT JOIN goal_triggers g ON g.id=c.trigger_id
                      WHERE p.baseline_id=%s""",
        (baseline,),
    ):
        version = p["version"]
        text = f"计划 V{version} · {p['reason']}"
        if p["parent_id"]:
            text = f"计划 V{version - 1} → V{version} · {p['reason']}。依据 {p['evidence']}"
            if p["source_id"]:
                text += " · " + refs[p["source_id"]]
            for label, key in (("保留", "keep"), ("重做", "redo"), ("新增", "add_keys"), ("移除", "retire")):
                if p[key]:
                    text += f"。{label} " + "、".join(p[key])
            if p["keep"]:
                text += "。保留节点的输入、授权与依赖未变"
            text += f"。影响验收项 {'、'.join(map(str, p['check_ids']))}，预计新增 {p['estimated_calls']} 次调用"
        items.append(
            {"event_id": p["id"], "created_at": p["created_at"], "actor": p["display_name"], "summary": text}
        )
    for g in tx.execute(
        """SELECT g.*,p.version FROM goal_triggers g JOIN goal_plans p ON p.id=g.plan_id
                           WHERE g.baseline_id=%s AND g.state IN ('pending','blocked')""",
        (baseline,),
    ):
        text = f"V{g['version']} · {g['reason']}。{g['block_reason'] or '等待协调者调整计划'}"
        items.append({"event_id": g["id"], "created_at": g["created_at"], "actor": "调整依据", "summary": text})
    for event in tx.execute(
        """SELECT v.*,a.display_name,e.operation,e.key,e.generation,f.summary,f.refs,f.verdict,
                   (SELECT count(*) FROM model_calls m WHERE m.org_id=v.org_id AND m.task_id=v.task_id
                    AND m.created_at<=v.created_at) AS calls
            FROM task_events v JOIN goal_executions e ON e.task_id=v.task_id JOIN actors a ON a.id=v.actor_id
            LEFT JOIN goal_findings f ON f.task_id=v.task_id AND v.event='done' WHERE e.baseline_id=%s""",
        (baseline,),
    ):
        label = {
            "done": "已完成",
            "waiting": "等待求证",
            "paused": "已暂停",
            "cancelled": "已取消",
            "reassign": "待改派",
            "blocked": "已阻塞",
            "resumed": "已恢复",
        }.get(event["event"])
        if not label:
            continue
        key = {"reply": "同伴答复", "replan": "调整计划"}.get(event["operation"], event["key"])
        text = f"{key} · 第 {event['generation']} 次 · {label}"
        if event["calls"]:
            text += f" · 累计调用 {event['calls']} 次"
        if event["verdict"] == "returned":
            text += " · 核对退回"
        elif event["verdict"] == "verified":
            text += " · 核对通过"
        if event["summary"]:
            text += "。" + event["summary"] + " · " + "、".join(refs.get(i, "已核对答复") for i in event["refs"])
        items.append(
            {
                "event_id": event["id"],
                "created_at": event["created_at"],
                "actor": event["display_name"],
                "summary": text,
            }
        )
    from worklore.development import feedback, service
    if tx.execute("SELECT 1 FROM development_jobs WHERE baseline_id=%s AND receipt IS NOT NULL",(baseline,)).fetchone():
        try:
            current=service.context(tx,actor,brief_id)
            row=feedback.latest(tx,current.job)
            if row:
                items.append({"event_id":row["id"],"created_at":row["observed_at"],"actor":"GitHub",
                    "summary":f"PR #{current.job['receipt']['number']} · {row['head_sha']} · "+feedback.summary(row["payload"])})
        except (HTTPException,ValueError):
            pass
    return sorted(items, key=lambda item: item["created_at"], reverse=True)
