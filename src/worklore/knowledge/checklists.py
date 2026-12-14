"""Project checklist suggestions grounded in stored, objective verification reports."""
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.db import Tx
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import Actor, lock_organization
from worklore.projects.access import require_capability

_REVISIONS = """
    SELECT r.*,p.source_brief_title,p.source_brief_id,p.source_baseline_id,p.source_baseline_version,
           p.source_failed_report_id,p.source_report_id,p.counterexample,p.verification
    FROM knowledge_revisions r JOIN knowledge_proposals p ON p.id=r.proposal_id
"""
_TRANSITIONS = {
    "accept": ({"pending"}, "active"),
    "edit": ({"pending", "active"}, "pending"),
    "discard": ({"pending"}, "discarded"),
    "retract": ({"active"}, "retracted"),
}


def checklist_category(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= 60 or not value.isprintable():
        raise HTTPException(422, "经验类别须为 1 到 60 个可显示字符")
    return value


def suggest(tx: Tx, report_ids: list[UUID]) -> dict | None:
    """A worker may suggest a check only after verified failure and repair."""
    from worklore.agents.tester import repaired_checklist_item

    if len(report_ids) != 2 or len(set(report_ids)) != 2:
        return None
    reports = tx.execute(
        """SELECT r.*,t.org_id,t.project_id,t.brief_id,b.title,v.version AS baseline_version,
                  s.commit_sha,s.base_sha,s.suite_id,rr.state AS route
           FROM verification_reports r
           JOIN tasks t ON t.id=r.task_id AND t.baseline_id=r.baseline_id AND t.kind='verify'
           JOIN baselines v ON v.id=r.baseline_id
           JOIN briefs b ON b.id=v.brief_id
           JOIN snapshots s ON s.id=r.snapshot_id AND s.baseline_id=v.id
           JOIN report_routes rr ON rr.report_id=r.id
           WHERE r.id=ANY(%s) ORDER BY r.round,r.id""", (report_ids,),
    ).fetchall()
    if len(reports) != 2:
        return None
    failed, passed = reports
    if (failed["task_id"] != passed["task_id"] or failed["baseline_id"] != passed["baseline_id"]
            or failed["round"] + 1 != passed["round"] or failed["commit_sha"] == passed["commit_sha"]
            or failed["base_sha"] != passed["base_sha"] or failed["suite_id"] != passed["suite_id"]
            or failed["route"] != "rework" or passed["route"] != "review"):
        return None
    item = repaired_checklist_item(failed, passed)
    if item is None:
        return None
    lock_organization(tx, passed["org_id"])
    return tx.execute(
        """INSERT INTO knowledge_proposals
               (org_id,project_id,source_brief_id,source_baseline_id,source_baseline_version,source_brief_title,
                source_failed_report_id,source_report_id,category,check_text,counterexample,verification)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING *""",
        (passed["org_id"], passed["project_id"], passed["brief_id"], passed["baseline_id"],
         passed["baseline_version"], passed["title"], failed["id"], passed["id"],
         item["category"], item["check_text"], Jsonb(item["counterexample"]), Jsonb(item["verification"])),
    ).fetchone() or tx.execute(
        "SELECT * FROM knowledge_proposals WHERE source_failed_report_id=%s AND source_report_id=%s",
        (failed["id"], passed["id"]),
    ).fetchone()


def curate(tx: Tx, owner: Actor, proposal_id: UUID, action: str, *, expected_version: int,
           command_id: UUID | None = None, project_id: UUID | None = None,
           check_text: str = "", category: str = "") -> dict:
    lock_organization(tx, owner.org_id)
    proposal = tx.execute(
        """SELECT * FROM knowledge_proposals
           WHERE id=%s AND org_id=%s AND project_id=coalesce(%s,project_id) FOR UPDATE""",
        (proposal_id, owner.org_id, project_id),
    ).fetchone()
    if not proposal:
        raise HTTPException(404, "经验建议不可用")
    project = require_capability(tx, owner, proposal["project_id"], "manage_members")
    if action not in _TRANSITIONS:
        raise HTTPException(422, "请选择有效的经验操作")
    if action == "edit":
        category = checklist_category(category)
        check_text = check_text.strip()
        if not 1 <= len(check_text) <= 2000 or "\x00" in check_text:
            raise HTTPException(422, "请填写有效的检查项")
    elif check_text or category:
        raise HTTPException(422, "请先保存修改，再决定是否收录")
    command = Command.prepare(owner, command_id or uuid4(), "knowledge.curate",
                              [proposal_id, action, expected_version, check_text, category])
    if saved := command.replay(tx):
        return tx.execute(_REVISIONS + " WHERE r.id=%s", (saved,)).fetchone()

    expect_version(proposal["version"], expected_version)
    allowed, state = _TRANSITIONS[action]
    if proposal["state"] not in allowed:
        raise HTTPException(409, "经验状态已变化，请刷新后重试")
    category = category or proposal["category"]
    check_text = check_text or proposal["check_text"]
    number = None
    if action == "accept":
        if tx.execute(
            """SELECT 1 FROM knowledge_proposals WHERE project_id=%s AND state='active'
               AND category=%s AND check_text=%s""", (project["id"], category, check_text),
        ).fetchone():
            raise HTTPException(409, "该类别已有相同的检查项")
        number = tx.execute(
            "SELECT coalesce(max(number),0)+1 AS next FROM knowledge_revisions WHERE proposal_id=%s",
            (proposal_id,),
        ).fetchone()["next"]
    version = expected_version + 1
    row = tx.execute(
        """INSERT INTO knowledge_revisions
               (proposal_id,org_id,project_id,number,version,category,check_text,state,actor_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (proposal_id, owner.org_id, project["id"], number, version, category, check_text, state, owner.id),
    ).fetchone()
    tx.execute("UPDATE knowledge_proposals SET category=%s,check_text=%s,state=%s,version=%s WHERE id=%s",
               (category, check_text, state, version, proposal_id))
    command.record(tx, row["id"], version, {"membership_id": str(project["membership_id"]), "action": action})
    return tx.execute(_REVISIONS + " WHERE r.id=%s", (row["id"],)).fetchone()


def recommend(tx: Tx, actor: Actor, project_id: UUID, category: str, *,
              exclude_brief_id: UUID | None = None) -> list[dict]:
    require_capability(tx, actor, project_id, "view")
    return tx.execute(
        _REVISIONS + """
        WHERE r.project_id=%s AND r.org_id=%s AND r.category=%s AND r.state='active'
          AND r.version=p.version AND p.source_brief_id IS DISTINCT FROM %s
        ORDER BY r.created_at,r.id
        """, (project_id, actor.org_id, checklist_category(category), exclude_brief_id),
    ).fetchall()


def adoption(tx: Tx, actor: Actor, brief: dict, shown: list[UUID], selected: list[UUID],
             skip_reason: str) -> list[dict]:
    if len(set(shown)) != len(shown) or len(set(selected)) != len(selected):
        raise HTTPException(422, "同一项经验只能处理一次")
    checks = (recommend(tx, actor, brief["project_id"], brief["category"], exclude_brief_id=brief["id"])
              if brief["category"] else [])
    if set(shown) != {check["id"] for check in checks} or not set(selected).issubset(shown):
        raise HTTPException(409, "推荐经验已变化，请刷新基线页面并重新选择")
    skip_reason = skip_reason.strip()
    if set(shown) - set(selected) and (not 1 <= len(skip_reason) <= 1000 or "\x00" in skip_reason):
        raise HTTPException(422, "请说明跳过经验的原因")
    fields = ("proposal_id", "category", "check_text", "source_brief_id", "source_baseline_id",
              "source_brief_title", "source_baseline_version", "source_failed_report_id", "source_report_id",
              "counterexample", "verification")
    decisions = []
    for check in checks:
        accepted = check["id"] in selected
        decision = {name: str(check[name]) if isinstance(check[name], UUID) else check[name] for name in fields}
        decision.update(revision_id=str(check["id"]), version=check["number"],
                        decision="adopt" if accepted else "skip", reason=None if accepted else skip_reason)
        decisions.append(decision)
    return decisions
