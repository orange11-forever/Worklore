"""Generate versioned delivery notes under a revocable project coordinator lease."""
from typing import Annotated
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints

from worklore.agents.ports import ModelCall, ModelError, log_call
from worklore.agents.runtime import fail, preparation, reserve_call
from worklore.delivery import approval
from worklore.identity.accounts import Actor
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import check_org_write, lock_organization
from worklore.projects.access import require_capability
from worklore.tasks.handoff import complete
from worklore.verification.artifacts import role_key
from worklore.verification.repository import git


class Notes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


def _inputs(tx, owner, report_id, expected):
    row = approval.source(tx, report_id, owner.org_id)
    expect_version(row["version"], expected)
    approval.authorize(tx, row, owner.id)
    previous = approval.latest_notes(tx, report_id)
    if previous and not previous["decision"] and approval.pending(tx, row, previous):
        raise HTTPException(409, "此版本已经提交审核")
    authority = (role_key(tx, owner.org_id, row["project_id"], owner.id, "owner"),
                 role_key(tx, owner.org_id, row["project_id"], row["reviewer_id"], "reviewer"))
    return row, previous, authority


def _call(row, previous):
    try:
        diff = git(row["project_id"], "diff", row["base_sha"], row["commit_sha"])
    except RuntimeError:
        raise approval.changed() from None
    data = {key: row[key] for key in ("goal", "checks", "results", "steps", "explanation",
                                     "repository", "work_branch", "target_branch", "commit_sha")}
    data.update(diff=diff, previous_summary=previous["summary"] if previous else "",
                feedback=previous["reason"] if previous and previous["decision"] == "return" else "")
    refs = [str(row[k]) for k in ("baseline_id", "snapshot_id", "report_id", "evidence_key")]
    if previous:
        refs.append(str(previous["id"]))
    return ModelCall(row["org_id"], "notes",
                     "根据本次差异和独立验证报告整理中文交付说明，写明改动、验证结果和复现步骤。"
                     "如有退回意见请逐条补充。保留原始结论，不宣称已经批准、推送或创建 PR。",
                     tuple(refs), data, Notes.model_json_schema(), row["model_alias"])


def submit(request, csrf, report_id, expected, command_id):
    app = request.app.state
    with app.transaction() as tx:
        owner = check_org_write(tx, request, csrf).actor
        ref = tx.execute(
            """SELECT t.project_id FROM verification_reports r JOIN tasks t ON t.id=r.task_id
               WHERE r.id=%s AND t.org_id=%s""", (report_id, owner.org_id),
        ).fetchone()
        if not ref:
            raise HTTPException(404, "报告不可用")
        project_id = ref["project_id"]
        require_capability(tx, owner, project_id, "manage_members")
        cmd = Command.prepare(owner, command_id, "review.request", [report_id, expected])
        if existing := cmd.replay(tx):
            if not tx.execute("SELECT 1 FROM review_requests WHERE id=%s AND org_id=%s", (existing, owner.org_id)
                              ).fetchone():
                raise HTTPException(409, "此请求尚未完成，请查看执行记录")
            return existing
        row, previous, authority = _inputs(tx, owner, report_id, expected)
        agent = Actor(row["executor_id"], owner.org_id, "org_agent", None)
        lease = preparation(tx, agent, project_id, "notes", row["brief_id"], owner.id)
        if not lease or not reserve_call(tx, lease, "project_read", command_id=command_id):
            raise HTTPException(409, "整理任务已暂停、已取消或正在执行")
        call = _call(row, previous)
        review_id = uuid4()
        version = previous["version"] + 1 if previous else 1
        cmd.record(tx, review_id, version, {"agent_id": str(agent.id), "owner": authority[0]})
        tx.execute("INSERT INTO coordinator_runs (org_id,command_id) VALUES (%s,%s)", (owner.org_id, command_id))

    model = app.model
    result = reason = failure = None
    try:
        result = model.complete(call)
        notes = Notes.model_validate(result.output)
        if "\x00" in notes.summary:
            raise ValueError
    except ModelError as exc:
        result, reason = exc.result, exc.reason
    except (ValueError, TimeoutError):
        reason = "invalid_response"

    # Revalidate after the provider returns. The savepoint keeps the attempt and budget
    # even when a pause, newer baseline or changed grant prevents publication.
    with app.transaction() as tx:
        lock_organization(tx, owner.org_id)
        call_id = log_call(tx, agent, project_id, call, result, reason=reason,
                           task_id=lease.task_id, simulated=model.simulated)
        try:
            with tx.transaction():
                if reason:
                    raise HTTPException(409, "协调智能体未能生成有效交付说明，请检查模型配置后重试")
                if (check_org_write(tx, request, csrf).actor != owner
                        or _inputs(tx, owner, report_id, expected) != (row, previous, authority)):
                    raise approval.changed()
                output = tx.execute(
                    """INSERT INTO delivery_notes
                         (org_id,project_id,report_id,verify_id,version,requester_id,coordinator_id,call_id,summary)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (owner.org_id, project_id, report_id, row["verify_id"], version, owner.id,
                     agent.id, call_id, notes.summary),
                ).fetchone()
                if not complete(tx, lease, output["id"]):
                    raise HTTPException(409, "整理任务已过期或被暂停")
                approval.request_review(tx, report_id, version, review_id=review_id)
        except HTTPException as exc:
            failure = exc
            fail(tx, lease, "交付说明未发布，请检查授权、执行状态和验证结果")
        tx.execute("""UPDATE coordinator_runs SET status=%s,call_id=%s WHERE org_id=%s AND command_id=%s""",
                   ("blocked" if failure else "completed", call_id, owner.org_id, command_id))
    if failure:
        raise failure
    return review_id
