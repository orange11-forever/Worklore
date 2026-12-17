"""Human clarifications are separately attributed evidence, never edits to a baseline."""
from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import project_scope
from worklore.identity.session import lock_organization
from worklore.sources.content import SECRET

from .contracts import WriteRequest
from .scope import digest, load_goal, record_source, unavailable
from .service import _require_preview, evidence_stamp


def _recipient(tx, goal, share_ref):
    if share_ref:
        source = next((r for r in goal.refs if r.id == share_ref and r.kind == "share"), None)
        if not source:
            raise unavailable()
        row = tx.execute(
            "SELECT owner_id AS actor_id FROM project_shares WHERE id=%s AND project_id=%s AND org_id=%s",
            (UUID(source.resource), goal.project_id, goal.org_id)).fetchone()
        role = "share"
    else:
        row = tx.execute("SELECT confirmed_by AS actor_id FROM baselines WHERE id=%s",
                         (goal.baseline_id,)).fetchone()
        role = "manage_members"
    if not row:
        raise unavailable()
    actor = Actor(row["actor_id"], goal.org_id, "human", None)
    project_scope(tx, goal.org_id, actor.id, goal.project_id, role)
    return actor.id, digest(evidence_stamp(tx, actor, goal.project_id, goal.refs))


def escalate(tx, goal, qid, gap):
    actor_id, stamp = _recipient(tx, goal, gap.share_ref)
    tx.execute("""INSERT INTO goal_decisions(question_id,actor_id,grant_digest) VALUES (%s,%s,%s)
                  ON CONFLICT (question_id) DO UPDATE SET actor_id=EXCLUDED.actor_id,
                  grant_digest=EXCLUDED.grant_digest WHERE goal_decisions.choice IS NULL""",
               (qid, actor_id, stamp))
    tx.execute("UPDATE goal_questions SET status='needs_human',version=version+1 WHERE id=%s", (qid,))


def _validate(tx, goal, row):
    ref = row["gap"].get("share_ref")
    if (row["requester_id"] not in goal.agents
            or _recipient(tx, goal, UUID(ref) if ref else None) != (row["actor_id"], row["grant_digest"])):
        raise unavailable()


def decision_body(tx, goal, row):
    _validate(tx, goal, row)
    evidence = tx.execute(
        """SELECT body,digest FROM evidence_versions WHERE id=%s AND project_id=%s AND org_id=%s
           AND kind='decision' AND resource=%s""",
        (row["evidence_id"], goal.project_id, goal.org_id, str(row["id"]))).fetchone()
    if not evidence or digest(evidence["body"]) != evidence["digest"]:
        raise unavailable()
    return evidence["body"]


def for_goal(tx: Tx, actor: Actor, baseline_id: UUID) -> list[dict]:
    if actor.kind != "human":
        return []
    try:
        goal = load_goal(tx, actor, baseline_id, strict_agents=False)
    except HTTPException:
        return []
    rows = tx.execute(
        """SELECT q.*,d.actor_id,d.choice,d.grant_digest,d.evidence_id
           FROM goal_questions q JOIN baselines b ON b.id=q.baseline_id
           JOIN goal_plans p ON p.baseline_id=q.baseline_id AND p.is_current
           JOIN goal_steps s ON s.plan_id=p.id AND s.task_id=q.task_id
           JOIN tasks t ON t.id=q.task_id AND t.executor_id=q.requester_id
           LEFT JOIN goal_decisions d ON d.question_id=q.id
           WHERE q.baseline_id=%s AND COALESCE(d.actor_id,b.confirmed_by)=%s
             AND q.status!='closed' AND (t.state IN ('waiting','paused') OR q.status='resolved')
           ORDER BY q.created_at""", (baseline_id, actor.id)).fetchall()
    result = []
    for row in rows:
        try:
            if row["actor_id"]:
                _validate(tx, goal, row)
            elif row["requester_id"] not in goal.agents:
                continue
            if row["choice"]:
                row["reason"] = decision_body(tx, goal, row)
            row["sources"] = [r for r in goal.refs if str(r.id) in row["gap"]["refs"]]
            row["replies"] = [r["reply"] for r in tx.execute(
                """SELECT r.executor_id,r.reply FROM goal_replies r
                   JOIN task_runs run ON run.task_id=%s AND run.epoch=%s
                   WHERE r.question_id=%s AND r.answered_at>=run.started_at ORDER BY r.round""",
                (row["task_id"], row["epoch"], row["id"]))
                if r["executor_id"] in goal.agents]
            for reply in row["replies"]:
                reply["sources"] = [r for r in goal.refs if str(r.id) in reply["refs"]]
            result.append(row)
        except HTTPException:
            continue
    return result


def inbox(tx: Tx, actor: Actor) -> list[dict]:
    lock_organization(tx, actor.org_id)
    pending = tx.execute(
        """SELECT DISTINCT b.id,left(v.goal,120) AS title,q.baseline_id FROM goal_decisions d
           JOIN goal_questions q ON d.question_id=q.id JOIN baselines v ON v.id=q.baseline_id
           JOIN briefs b ON b.id=v.brief_id AND b.baseline_version=v.version
           WHERE d.actor_id=%s AND b.org_id=%s AND q.status='needs_human' AND d.choice IS NULL
           ORDER BY b.id""", (actor.id, actor.org_id)).fetchall()
    return [{"category": "待决策", "title": b["title"], "label": "澄清目标依据",
             "url": f"/goals/{b['id']}#question-{row['id']}"}
            for b in pending for row in for_goal(tx, actor, b["baseline_id"])
            if row["status"] == "needs_human"]


def resolve(tx: Tx, write: WriteRequest, question_id: UUID, choice: str, reason: str) -> UUID:
    from .dispatch import wake

    actor = write.actor
    lock_organization(tx, actor.org_id)
    item = tx.execute(
        """SELECT q.baseline_id FROM goal_questions q JOIN goal_decisions d ON d.question_id=q.id
           WHERE q.id=%s AND d.actor_id=%s""", (question_id, actor.id)).fetchone()
    if not item:
        raise unavailable()
    goal = load_goal(tx, actor, item["baseline_id"], strict_agents=False)
    _require_preview(tx, write, goal.project_id)
    row = next((r for r in for_goal(tx, actor, goal.baseline_id) if r["id"] == question_id), None)
    if not row:
        raise unavailable()
    reason = reason.strip()
    command = Command.prepare(actor, write.command_id, "goal.resolve",
                              [question_id, write.expected_version, choice, reason])
    if saved := command.replay(tx):
        return saved
    expect_version(row["version"], write.expected_version)
    if row["status"] != "needs_human" or row["choice"]:
        raise HTTPException(409, "问题已经处理")
    if choice not in ("clarify", "change_scope") or not 1 <= len(reason) <= 2000 or SECRET.search(reason):
        raise HTTPException(422, "请选择处理方式并填写不含凭据的决定理由")
    if row["gap"].get("share_ref") and choice == "change_scope":
        raise HTTPException(403, "分享者只能说明已分享的内容")
    ref = record_source(tx, actor.org_id, goal.project_id, "decision", str(question_id),
                        str(row["version"]), reason)
    tx.execute("""UPDATE goal_decisions SET choice=%s,evidence_id=%s,decided_at=clock_timestamp()
                  WHERE question_id=%s""", (choice, ref.id, question_id))
    tx.execute("UPDATE goal_questions SET status=%s,version=version+1 WHERE id=%s",
               ("resolved" if choice == "clarify" else choice, question_id))
    if choice == "clarify":
        wake(tx, row["task_id"])
    return command.record(tx, ref.id, row["version"] + 1, {"grant": row["grant_digest"]})
