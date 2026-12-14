"""Objective observations are authoritative. Model output can only explain them."""
from uuid import UUID

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.agents.ports import ModelCall, ModelError, log_call
from worklore.agents.runtime import reserve_call
from worklore.agents.tester import Explanation
from worklore.identity.session import lock_organization
from worklore.knowledge.checklists import suggest
from worklore.tasks.handoff import complete, live_task
from worklore.verification import runner, wl128
from worklore.verification.artifacts import coverage_valid, digest, verify_inputs
from worklore.verification.pipeline import actor_for, alias_for
from worklore.verification.rework import route_result


def command_digest():
    return digest([runner.CHECK_COMMAND, runner.driver_digest()])


def evidence_key(base, snapshot, suite, image_id):
    return digest({
        "baseline": [base["id"], base["version"], base["goal"], base["checks"]],
        "base": snapshot.base_sha, "commit": snapshot.commit_sha, "files": snapshot.digests,
        "suite": [suite.id, suite.version, digest([suite.source, dict(suite.mapping), dict(suite.bindings)])],
        "oracle": [wl128.VERSION, wl128.PROBES], "command": command_digest(), "image": image_id,
    })


def current_evidence(tx, report_id: UUID) -> bool:
    """Read-only screening for list views. Approval also checks the actual Git tree."""
    row = tx.execute(
        """SELECT r.command_digest,r.check_version,s.suite_id FROM verification_reports r
           JOIN tasks t ON t.id=r.task_id AND t.output_id=r.id AND t.state='done'
           JOIN snapshots s ON s.id=r.snapshot_id
           JOIN project_repositories p ON p.project_id=t.project_id AND p.base_sha=s.base_sha
           WHERE r.id=%s AND r.success""", (report_id,),
    ).fetchone()
    return bool(row and row["command_digest"] == command_digest() and row["check_version"] == wl128.VERSION
                and coverage_valid(tx, row["suite_id"]))


def report_reusable(tx, report_id: UUID) -> bool:
    report = tx.execute(
        """SELECT r.*, t.org_id FROM verification_reports r JOIN tasks t ON t.id=r.task_id
           WHERE r.id=%s AND r.success""", (report_id,),
    ).fetchone()
    if not report:
        return False
    lock_organization(tx, report["org_id"])
    task = tx.execute("SELECT * FROM tasks WHERE id=%s AND state='done' AND output_id=%s",
                      (report["task_id"], report_id)).fetchone()
    if not task or report["check_version"] != wl128.VERSION or report["command_digest"] != command_digest():
        return False
    try:
        snapshot, suite = verify_inputs(tx, task, report["tester_id"])
        base = tx.execute("SELECT * FROM baselines WHERE id=%s", (task["baseline_id"],)).fetchone()
        return (snapshot.id == report["snapshot_id"] and report["baseline_id"] == base["id"]
                and evidence_key(base, snapshot, suite, report["image_id"]) == report["evidence_key"])
    except (ValueError, RuntimeError, HTTPException):
        return False


def verify(transaction, model, lease):
    with transaction() as tx:
        task = live_task(tx, lease)
        if not task:
            return
        snapshot, suite = verify_inputs(tx, task, lease.executor_id)
        base = tx.execute("SELECT * FROM baselines WHERE id=%s", (task["baseline_id"],)).fetchone()
        permit = reserve_call(tx, lease, "run_checks")
        if not permit:
            return
    raw = runner.run_checks(snapshot, suite, permit)
    outcome = wl128.grade_wl128(raw)
    key = evidence_key(base, snapshot, suite, raw.image_id)
    with transaction() as tx:
        task = live_task(tx, lease)
        if not task:
            return
        if verify_inputs(tx, task, lease.executor_id) != (snapshot, suite):
            raise HTTPException(409, "待验收版本已变化")
        call = ModelCall(
            task["org_id"], "verify", "解释独立检查和回归测试结果，给出复现步骤。结论由执行器决定。",
            (str(task["id"]), str(snapshot.id), str(suite.id), key),
            {"checks": base["checks"], "actions": wl128.probes(), "results": outcome.items,
             "tests_passed": raw.tests_passed,
             "test_log": raw.log[:8000]}, Explanation.model_json_schema(), alias_for(tx, lease),
        )
        if not reserve_call(tx, lease, "model"):
            return

    result = reason = None
    try:
        result = model.complete(call)
        summary = Explanation.model_validate(result.output)
        if "\x00" in summary.explanation + summary.steps:
            raise ValueError
    except ModelError as exc:
        result, reason = exc.result, exc.reason
    except (ValueError, TimeoutError):
        reason = "invalid_response"
    with transaction() as tx:
        lock_organization(tx, lease.org_id)
        call_id = log_call(tx, actor_for(lease), task["project_id"], call, result, reason=reason,
                           task_id=lease.task_id, simulated=model.simulated)
        if not live_task(tx, lease):
            complete(tx, lease, call_id)
            return
        if verify_inputs(tx, task, lease.executor_id) != (snapshot, suite):
            raise HTTPException(409, "用例或待验收提交已变更")
        if reason:
            from worklore.agents.runtime import fail
            fail(tx, lease, "测试智能体未能生成有效说明，请恢复后重新验证")
            return
        number = tx.execute("SELECT count(*)+1 AS n FROM verification_reports WHERE task_id=%s",
                            (lease.task_id,)).fetchone()["n"]
        report = tx.execute(
            """INSERT INTO verification_reports
                (task_id,snapshot_id,baseline_id,tester_id,call_id,round,evidence_key,command_digest,
                 image_id,check_version,results,passed,tests_passed,raw_log,explanation,steps)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (lease.task_id, snapshot.id, base["id"], lease.executor_id, call_id, number,
             key, command_digest(), raw.image_id, wl128.VERSION, Jsonb(outcome.items),
             outcome.passed, raw.tests_passed, raw.log.replace("\x00","�"), summary.explanation, summary.steps),
        ).fetchone()
        if complete(tx, lease, report["id"]):
            if route_result(tx, report["id"]) == "review" and number > 1:
                previous = tx.execute(
                    "SELECT id FROM verification_reports WHERE task_id=%s AND round=%s",
                    (lease.task_id, number - 1),
                ).fetchone()
                suggest(tx, [previous["id"], report["id"]])
            return report
