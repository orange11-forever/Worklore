"""Confirm project shares and snapshot any project experience chosen by the owner."""
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from worklore.db import Tx
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import Actor, lock_organization
from worklore.knowledge.checklists import adoption
from worklore.projects.access import require_capability


class BaselineDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    checks: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]] = Field(
        min_length=1, max_length=50)

    @field_validator("goal", "checks")
    @classmethod
    def persistable(cls, value):
        if any("\x00" in text for text in ([value] if isinstance(value, str) else value)):
            raise ValueError("无效的文本内容")
        return value

    @field_validator("checks")
    @classmethod
    def unique_checks(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("请合并重复的验收项")
        return value


class Baseline(BaselineDraft):
    model_config = ConfigDict(extra="ignore")
    id: UUID
    version: int
    brief_id: UUID
    project_id: UUID
    org_id: UUID
    source_ids: list[UUID]
    knowledge_decisions: list[dict] = Field(default_factory=list)


def brief_scope(tx: Tx, actor: Actor, brief_id: UUID, capability="manage_members"):
    lock_organization(tx, actor.org_id)
    row = tx.execute("SELECT * FROM briefs WHERE id=%s AND org_id=%s AND workflow='wl128' FOR UPDATE",
                     (brief_id, actor.org_id)).fetchone()
    if not row:
        raise HTTPException(404, "需求不可用")
    project = require_capability(tx, actor, row["project_id"], capability)
    return row, project


def selected_copies(tx: Tx, org_id: UUID, project_id: UUID, shares: list[UUID]):
    if not shares or len(set(shares)) != len(shares) or len(shares) > 50:
        raise HTTPException(422, "请选择 1 至 50 份不同的分享")
    rows = tx.execute(
        """SELECT id,fields FROM project_shares WHERE id=ANY(%s) AND org_id=%s AND project_id=%s FOR SHARE""",
        (shares, org_id, project_id),
    ).fetchall()
    if len(rows) != len(shares):
        raise HTTPException(404, "所选的分享不可用")
    by_id = {r["id"]: r["fields"] for r in rows}
    return [by_id[i] for i in shares]


def save_draft(tx: Tx, brief: dict, draft: BaselineDraft, shares: list[UUID], call_id: UUID):
    row = tx.execute(
        """INSERT INTO baseline_drafts (org_id,project_id,brief_id,revision,call_id,source_ids,goal,checks)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (brief["org_id"], brief["project_id"], brief["id"], brief["version"] + 1, call_id,
         shares, draft.goal, draft.checks),
    ).fetchone()
    tx.execute("UPDATE briefs SET version=version+1 WHERE id=%s", (brief["id"],))
    return row["id"]


def confirm_baseline(tx: Tx, actor: Actor, draft_id: UUID, expected_version: int, *,
                     command_id: UUID | None = None, knowledge_seen: list[UUID] | None = None,
                     knowledge_ids: list[UUID] | None = None, knowledge_skip_reason: str = "") -> Baseline:
    draft = tx.execute(
        "SELECT * FROM baseline_drafts WHERE id=%s AND org_id=%s", (draft_id, actor.org_id),
    ).fetchone()
    if not draft:
        raise HTTPException(404, "待确认版本不可用")
    brief, project = brief_scope(tx, actor, draft["brief_id"])
    seen, selected = knowledge_seen or [], knowledge_ids or []
    payload = [draft_id, expected_version]
    if seen or selected or knowledge_skip_reason:
        payload.extend((sorted(seen), sorted(selected), knowledge_skip_reason))
    command = Command.prepare(actor, command_id or uuid4(), "baseline.confirm", payload)
    if saved := command.replay(tx):
        return Baseline.model_validate(tx.execute("SELECT * FROM baselines WHERE id=%s", (saved,)).fetchone())
    expect_version(brief["version"], expected_version)
    expect_version(draft["revision"], expected_version)
    selected_copies(tx, actor.org_id, project["id"], draft["source_ids"])
    decisions = adoption(tx, actor, brief, seen, selected, knowledge_skip_reason)
    checks = list(draft["checks"])
    for decision in decisions:
        if decision["decision"] == "adopt":
            if decision["check_text"] not in checks:
                checks.append(decision["check_text"])
            decision["check_number"] = checks.index(decision["check_text"]) + 1
    if len(checks) > 50:
        raise HTTPException(422, "基线最多可确认 50 项检查，请减少采纳项")
    row = tx.execute(
        """INSERT INTO baselines (org_id,project_id,brief_id,version,draft_id,confirmed_by,source_ids,goal,checks,
                                  knowledge_decisions)
           SELECT org_id,project_id,brief_id,%s,id,%s,source_ids,goal,%s,%s
           FROM baseline_drafts WHERE id=%s RETURNING *""",
        (brief["baseline_version"] + 1, actor.id, checks, Jsonb(decisions), draft_id),
    ).fetchone()
    tx.execute("UPDATE briefs SET baseline_version=%s,version=version+1 WHERE id=%s", (row["version"], brief["id"]))
    tx.execute(
        """INSERT INTO brief_events (brief_id,actor_id,baseline_id,event) VALUES (%s,%s,%s,%s)""",
        (brief["id"], actor.id, row["id"], "confirmed" if row["version"] == 1 else "superseded"),
    )
    # Revoke pending effects without disturbing historical task outputs or reports.
    from worklore.tasks.handoff import stop
    for task in tx.execute(
        """SELECT * FROM tasks WHERE brief_id=%s AND baseline_id IS NOT NULL
           AND state NOT IN ('done','cancelled') FOR UPDATE""",
        (brief["id"],),
    ).fetchall():
        stop(tx, task, "cancelled", actor.id, "需求已更新")
    command.record(tx, row["id"], row["version"], {"membership_id": str(project["membership_id"]),
                                                  "draft": str(draft_id)})
    return Baseline.model_validate(row)
