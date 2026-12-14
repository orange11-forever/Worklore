"""Serialize connector attempts without keeping permission locks across network calls."""
from dataclasses import fields, replace
from uuid import UUID

from fastapi import HTTPException

from worklore.db import transaction as db_transaction
from worklore.delivery.approval import ApprovalScope, Candidate, changed
from worklore.delivery.port import (
    BaseMoved,
    Drift,
    PushReceipt,
    assert_target,
    checked_receipt,
)
from worklore.delivery.service import Delivery, authorized_scope
from worklore.tasks import events
from worklore.verification.artifacts import digest


def _load(tx, operation_id):
    row = tx.execute(
        """SELECT d.*,q.scope,q.fingerprint FROM deliveries d JOIN review_requests q ON q.id=d.review_id
           WHERE d.id=%s""", (operation_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "交付记录不可用")
    # A late receipt still belongs to the original intent, even if authority has since changed.
    data = row["scope"].copy()
    if digest(data) != row["fingerprint"] or any(
        data.get(k) != str(row[k]) for k in ("org_id", "project_id", "task_id", "repository",
                                              "base_sha", "commit_sha", "work_branch", "target_branch")
    ):
        raise changed()
    for field in fields(Candidate):
        if field.type is UUID:
            data[field.name] = UUID(data[field.name])
    data["actions"] = tuple(data["actions"])
    return row, ApprovalScope(**data, decision_id=row["decision_id"], review_id=row["review_id"])


def _status(tx, operation_id, status, reason):
    row = tx.execute(
        """UPDATE deliveries SET status=%s,reason=%s,
                delivered_at=CASE WHEN %s='delivered' THEN clock_timestamp() END
           WHERE id=%s RETURNING *""", (status, reason, status, operation_id),
    ).fetchone()
    return Delivery.from_row(row)


def _guard(tx, scope, operation_id, action=None, *, prior_pr=None):
    if authorized_scope(tx, scope.decision_id) != scope:
        raise changed()
    if action:
        # Never consume a second slot on recovery of a committed write.
        if not tx.execute(
            """UPDATE tasks t SET tools_used=tools_used+1 FROM projects p
               WHERE t.id=%s AND p.id=t.project_id AND t.tools_used<least(t.tool_limit,p.tool_call_limit)
               RETURNING t.id""", (scope.task_id,),
        ).fetchone():
            raise Drift("交付工具额度不足，请核对任务并重新申请")
        column = {"push": "push_started_at", "create_pr": "pr_started_at"}[action]
        if not tx.execute(
            f"""UPDATE deliveries SET {column}=clock_timestamp(),
                   expected_pr_number=coalesce(expected_pr_number,%s)
                WHERE id=%s AND {column} IS NULL RETURNING id""",
            (prior_pr, operation_id),
        ).fetchone():
            raise RuntimeError("操作已发出，无法确认响应")


def _record_push(transaction, operation):
    with transaction() as tx:
        tx.execute("""UPDATE deliveries SET pushed_at=coalesce(pushed_at,clock_timestamp()),
                      status='pushed',reason='' WHERE id=%s""", (operation["id"],))


def _resume(transaction, repo, op, scope):
    operation_id = op["id"]
    head = repo.read_head(scope.work_branch)
    known = None
    if head and not op["push_started_at"]:
        with transaction() as tx:
            known = tx.execute(
                """SELECT d.commit_sha,coalesce(d.pr_number,d.expected_pr_number) AS pr_number,d.pr_started_at,
                          prev.brief_id = current_task.brief_id AS same_brief
                   FROM deliveries d JOIN tasks prev ON prev.id=d.task_id
                   JOIN tasks current_task ON current_task.id=%s
                   WHERE d.project_id=%s AND d.org_id=%s AND d.repository=%s AND d.work_branch=%s
                     AND d.target_branch=%s AND d.simulated=%s AND d.pushed_at IS NOT NULL AND d.id<>%s
                   ORDER BY d.pushed_at DESC LIMIT 1""",
                (scope.task_id, scope.project_id, scope.org_id, scope.repository, scope.work_branch, scope.target_branch,
                 op["simulated"], operation_id),
            ).fetchone()
        if not known or head != known["commit_sha"]:
            raise Drift("工作分支已有未核对的内容")
        if not known["same_brief"]:
            raise Drift("工作分支已用于另一条需求，请指定空闲分支并重新审批")
        previous = repo.find_pr(replace(scope, commit_sha=head))
        if known["pr_number"] and (not previous or previous.number != known["pr_number"]):
            raise Drift("无法确认原有 PR")
        if not previous and known["pr_started_at"]:
            raise RuntimeError("前一次创建 PR 的结果仍不明确")
        if previous:
            known["pr_number"] = checked_receipt(previous, replace(scope, commit_sha=head)).number

    expected_number = op["pr_number"] or op["expected_pr_number"] or (known and known["pr_number"])
    if head != scope.commit_sha:
        if op["pushed_at"] or (head and op["push_started_at"]):
            raise Drift("工作分支已变化，请重新整合并验证")
        if op["push_started_at"]:
            raise RuntimeError("上次推送结果不明")
        if repo.read_base() != scope.base_sha:
            raise Drift("目标分支已变化，请重新整合并验证")
        with transaction() as tx:
            _guard(tx, scope, operation_id, "push", prior_pr=expected_number)
        pushed = repo.push(scope, expected=head)
        if pushed != PushReceipt(scope.work_branch, scope.commit_sha):
            raise Drift("推送回执不匹配")
        _record_push(transaction, op)
        if repo.read_head(scope.work_branch) != scope.commit_sha:
            raise Drift("工作分支已变化，请重新整合并验证")
    elif not op["pushed_at"]:
        _record_push(transaction, op)

    receipt = repo.find_pr(scope)
    if receipt is None:
        if op["pr_started_at"] or expected_number:
            raise RuntimeError("无法确认原有 PR")
        if repo.read_head(scope.work_branch) != scope.commit_sha or repo.read_base() != scope.base_sha:
            raise Drift("分支已变化，保留已推送的提交，请重新验证")
        with transaction() as tx:
            _guard(tx, scope, operation_id, "create_pr")
        receipt = repo.create_pr(scope)

    checked_receipt(receipt, scope)
    if expected_number and expected_number != receipt.number:
        raise Drift("PR 编号发生变化")
    with transaction() as tx:
        tx.execute("UPDATE deliveries SET pr_number=%s,pr_url=%s WHERE id=%s",
                   (receipt.number, receipt.url, operation_id))
    if repo.read_head(scope.work_branch) != scope.commit_sha or repo.read_base() != scope.base_sha:
        raise Drift("回执到达后分支已移动，需人工复核")
    with transaction() as tx:
        _guard(tx, scope, operation_id)
        tx.execute(
            """UPDATE tasks SET state='done',reason=%s,output_id=%s,version=version+1 WHERE id=%s""",
            ("演练交付已完成" if op["simulated"] else "已创建待评审 PR", operation_id, scope.task_id),
        )
        events.record(tx, scope.task_id, "已核对交付回执", scope.coordinator_id,
                      recipient_id=scope.requester_id)
        return _status(tx, operation_id, "delivered", "")


def reconcile(operation_id: UUID, *, transaction=db_transaction, repository=None) -> Delivery:
    # Only this connector mutex spans the wire. Separate, short transactions
    # durably reserve each action and permit cancellation while a call is in flight.
    with transaction() as mutex:
        op, scope = _load(mutex, operation_id)
        if repository is None:
            from worklore.delivery.github import GitHub
            repository = GitHub.from_env(scope.org_id, scope.project_id)
        assert_target(repository, scope)
        if op["simulated"] != repository.simulated:
            raise ValueError("演练和真实交付不能混用")
        mutex.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,5))", (str(scope.project_id),))
        op, scope = _load(mutex, operation_id)
        if op["status"] in {"delivered", "needs_review", "cancelled"}:
            return Delivery.from_row(op)
        try:
            return _resume(transaction, repository, op, scope)
        except HTTPException:
            task = mutex.execute("SELECT state FROM tasks WHERE id=%s", (scope.task_id,)).fetchone()
            if task["state"] == "cancelled":
                return _status(mutex, operation_id, "cancelled", "任务已取消，保留已有外部操作")
            return _status(mutex, operation_id, "needs_review", "授权或审批已改变，请重新核对")
        except BaseMoved as exc:
            # GitHub acknowledged the scoped PR, but its base has advanced.
            # Keep the link without treating the stale evidence as delivery.
            receipt = exc.receipt
            if receipt.commit_sha == scope.commit_sha:
                mutex.execute(
                    """UPDATE deliveries SET pr_number=%s,pr_url=%s WHERE id=%s
                       AND coalesce(pr_number,expected_pr_number,%s)=%s""",
                    (receipt.number, receipt.url, operation_id, receipt.number, receipt.number),
                )
            return _status(mutex, operation_id, "needs_review", str(exc))
        except Drift as exc:
            return _status(mutex, operation_id, "needs_review", str(exc))
        except (OSError, RuntimeError, ValueError):
            return _status(mutex, operation_id, "unknown", "远端结果不明确，请人工核对后再对账")
