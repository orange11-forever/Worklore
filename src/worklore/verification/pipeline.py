"""Development and test work use different roles, data and output contracts."""
from fastapi import HTTPException

from worklore.agents.coordinator import Attempt
from worklore.agents.developer import Patch, implement
from worklore.agents.ports import ModelCall, ModelError, log_call
from worklore.agents.runtime import fail, reserve_call
from worklore.agents.tester import TestFile, prepare_checks
from worklore.identity.accounts import Actor
from worklore.tasks.handoff import complete, live_task
from worklore.verification.artifacts import advance, store_file
from worklore.verification.repository import ensure_repository, read_tree
from worklore.verification.runner import RunnerBlocked
from worklore.verification.wl128 import PROBES


def actor_for(lease):
    return Actor(lease.executor_id, lease.org_id, "org_agent", None)


def alias_for(tx, lease):
    return tx.execute("SELECT model_alias FROM agent_configs WHERE actor_id=%s", (lease.executor_id,)).fetchone()[
        "model_alias"
    ]


def _prepare(tx, lease, task):
    if not reserve_call(tx, lease, "project_read"):
        return None
    project = task["project_id"]
    base = tx.execute("SELECT * FROM baselines WHERE id=%s", (task["baseline_id"],)).fetchone()
    if len(base["checks"]) != len(PROBES):
        raise HTTPException(409, "当前隔离样例仅接受 WL-128 的四项检查")
    repository = ensure_repository(tx, project)
    sha = repository["base_sha"]
    sources = read_tree(project, sha)
    data = {"goal": base["goal"], "checks": base["checks"], "files": sources}
    refs = [str(lease.task_id), str(task["baseline_id"]), sha]
    if task["kind"] == "implement":
        schema = Patch
        prompt = ("实现负责人和状态筛选，返回完整 filter.mjs。保持 applyFilter 接口及状态，"
                  "仅支持独立纯函数，无导入、无外部访问。清除负责人只改变 owner。")
        last = tx.execute(
            """SELECT r.id,r.results,r.steps,r.explanation,r.raw_log,a.source FROM verification_reports r
               JOIN snapshots s ON r.snapshot_id=s.id JOIN artifacts a ON s.patch_id=a.id
               WHERE r.baseline_id=%s AND NOT r.success ORDER BY r.round DESC LIMIT 1""",
            (base["id"],),
        ).fetchone()
        if last:
            refs.append(str(last["id"]))
            last["raw_log"] = last["raw_log"][:8000]
            data["failure"] = last
        elif repository["repository"] == "rework/task-board/" + project.hex:
            # Independently reproduce the registered starting defect before
            # allowing the developer to repair it in response to the report.
            refs.append("rework")
            prompt = ("本次是独立返工试验的首次交接。检查并提交待复现的原始 filter.mjs，"
                      "source 必须逐字保留输入文件。收到独立验证报告后再修复。")
    else:
        schema = TestFile
        prompt = ("独立编写 Node 22 回归用例，返回 tests/owner.test.mjs 完整文件，使用 node:test 和 "
                  "node:assert/strict，从 ../filter.mjs 导入 applyFilter。工作目录是项目根。"
                  "mapping 的键是 owner（指定负责人）、unassigned（未分配）、combined（组合条件）、"
                  "clear_owner（仅清除负责人）。每个键的 check 是对应的基线验收项序号（从1开始），"
                  "test 是文件中唯一的顶层测试名称。若与 WL-128 不能逐一对应，返回空对象拒绝执行。")
    if not reserve_call(tx, lease, "model"):
        return None
    return ModelCall(lease.org_id, task["kind"], prompt, tuple(refs), data, schema.model_json_schema(),
                     alias_for(tx, lease))


def _author(transaction, model, lease, task, call):
    attempt = Attempt(model)
    reason = None
    try:
        if task["kind"] == "implement":
            authored = implement(lease, attempt, call=call)
            unchanged = authored.source == call.inputs["files"]["filter.mjs"]
            if unchanged != ("rework" in call.input_refs):
                raise ValueError("提交内容不符合本轮任务")
        else:
            authored = prepare_checks(lease, attempt, call=call)
    except ModelError as exc:
        attempt.result, reason = exc.result, exc.reason
    except (ValueError, TimeoutError):
        reason = "invalid_response"
    with transaction() as tx:
        call_id = log_call(tx, actor_for(lease), task["project_id"], call, attempt.result,
                           task_id=task["id"], reason=reason, simulated=attempt.simulated)
        if reason:
            fail(tx, lease, "模型未返回有效文件，请核对配置和输出范围后再试")
            return
        active = live_task(tx, lease)
        if not active:
            complete(tx, lease, call_id)
            return
        if task["kind"] == "implement" and not reserve_call(tx, lease, "propose_change"):
            return
        if ensure_repository(tx, task["project_id"])["base_sha"] != call.input_refs[2]:
            fail(tx, lease, "仓库基准已变更，请重新执行")
            return
        artifact_id = store_file(tx, active, call_id, call.input_refs[2], authored)
        if complete(tx, lease, artifact_id):
            advance(tx, task["baseline_id"], lease.executor_id)


def execute(transaction, model, lease):
    from worklore.verification.reports import verify

    try:
        with transaction() as tx:
            task = live_task(tx, lease)
            if not task:
                return
            if task["kind"] == "verify":
                call = None
            elif task["kind"] in {"implement", "prepare_checks"}:
                call = _prepare(tx, lease, task)
                if not call:
                    return
            else:
                raise HTTPException(403, "当前任务不允许自动执行")
        if call:
            _author(transaction, model, lease, task, call)
        else:
            verify(transaction, model, lease)
    except (HTTPException, RunnerBlocked, ValueError, RuntimeError) as exc:
        reason = exc.detail if isinstance(exc, HTTPException) else (
            str(exc) if isinstance(exc, RunnerBlocked) else "仓库、快照或检查输入不可用"
        )
        with transaction() as tx:
            fail(tx, lease, reason)
