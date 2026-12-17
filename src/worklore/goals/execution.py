"""Read-only model actions. Grant changes and accounting are checked on both sides of I/O."""
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from worklore.agents.ports import ModelCall, ModelError, ModelPort, log_call
from worklore.agents.runtime import reserve_call
from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.session import lock_organization
from worklore.sources.content import SECRET
from worklore.tasks import handoff

from . import dispatch, plan, questions, replan, service
from .scope import digest


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: Annotated[str, StringConstraints(min_length=1, max_length=3000, strip_whitespace=True)]
    refs: list[UUID] = Field(max_length=501)
    check_ids: list[Annotated[int, Field(strict=True, ge=1)]] = Field(min_length=1, max_length=50)
    gaps: list[questions.Gap] = Field(default_factory=list, max_length=1)
    verdict: Literal["observed", "needs_evidence", "verified", "returned"]
    rework_keys: list[plan.Key] = Field(default_factory=list, max_length=48)


def _validate(job, result, visible):
    if SECRET.search(result.model_dump_json()) or "\\u0000" in result.model_dump_json():
        raise ValueError("含敏感或无效内容")
    if not set(result.refs) <= set(visible) or len(set(result.refs)) != len(result.refs):
        raise ValueError("请仅引用可见资料")
    if job["operation"] == "reply":
        if any(s.id not in visible or s.last > visible[s.id] or s.first > s.last for s in result.spans):
            raise ValueError("答复行号不在可见范围")
        return
    if (set(job["check_ids"]) != set(result.check_ids)
            or len(result.check_ids) != len(set(result.check_ids))):
        raise ValueError("未覆盖分配的验收项")
    if result.gaps or result.verdict == "needs_evidence":
        if not result.gaps or result.rework_keys or result.verdict not in ("observed", "needs_evidence"):
            raise ValueError("只允许提出一个有依据的缺口")
        gap = result.gaps[0]
        if gap.check_id not in result.check_ids or not set(gap.refs) <= set(visible):
            raise ValueError("求证范围超出本次任务")
        return
    valid = ("verified", "returned") if job["operation"] == "challenge" else ("observed",)
    if not result.refs or result.verdict not in valid or (result.rework_keys and result.verdict != "returned"):
        raise ValueError("结论与职责或依据不一致")


def _late(tx, lease, output_id):
    tx.execute(
        """INSERT INTO late_results(task_id,epoch,output_id)
           SELECT task_id,epoch,%s FROM task_runs WHERE task_id=%s AND org_id=%s AND epoch=%s AND attempt=%s
             AND executor_id=%s AND output_id IS DISTINCT FROM %s ON CONFLICT DO NOTHING""",
        (output_id, lease.task_id, lease.org_id, lease.epoch, lease.attempt, lease.executor_id, output_id),
    )


def submit(tx: Tx, lease: handoff.Lease, result: Finding, *, call_id=None) -> bool:
    task = handoff.live_task(tx, lease, completing=True)
    if not task:
        _late(tx, lease, call_id or uuid4())
        return False
    job = dispatch.execution(tx, lease.task_id)
    if job["internal_id"]:
        raise HTTPException(422, "内部任务不能提交调查结果")
    _validate(job, result, set(job["source_ids"]))
    if result.gaps:
        questions.ask(tx, lease, result.gaps[0])
        return True
    deps = dispatch.predecessors(tx, lease.task_id)
    if result.rework_keys and not set(result.rework_keys) <= {d["key"] for d in deps}:
        raise ValueError("退回对象须为本次核对的上游")
    out = uuid4()
    if not handoff.complete(tx, lease, out):
        return False
    tx.execute(
        """INSERT INTO goal_findings(id,task_id,call_id,summary,refs,check_ids,gaps,verdict)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
        (out, lease.task_id, call_id, result.summary, result.refs, result.check_ids, Jsonb([]), result.verdict),
    )
    if result.verdict == "returned":
        keys = tuple(result.rework_keys or [r["key"] for r in deps])
        replan.enqueue(tx, task["id"], result.summary, keys=keys)
    else:
        dispatch.advance(tx, task["id"])
    return True


def _sources(tx, goal, job):
    refs = {r.id: r for r in goal.refs}
    slices, left = [], 24576
    for key in job["source_ids"]:
        ref = refs[key]
        row = tx.execute("SELECT body FROM evidence_versions WHERE id=%s", (key,)).fetchone()
        lines = row["body"].splitlines()
        shown = []
        for line in lines[:80]:
            count = len(line.encode()) + 1
            if count > left:
                break
            shown.append(line)
            left -= count
        if shown:
            slices.append({"id": str(key), "name": ref.resource, "revision": ref.revision, "first": 1,
                               "last": len(shown), "text": "\n".join(shown), "truncated": len(shown)<len(lines)})
        if not left or len(slices) == 12:
            break
    if not slices:
        raise HTTPException(409, "没有可核对的资料片段，请缩小来源范围")
    return slices


def _request(tx, task, job, correction):
    goal = dispatch.authorized_goal(tx, task)
    op = job["operation"]
    sources = _sources(tx, goal, job)
    body = {"goal": goal.goal, "checks": {str(i): goal.checks[i-1] for i in job["check_ids"]},
            "key": job["key"], "sources": sources, "correction": correction,
            "expected_check_ids": list(job["check_ids"]), "allowed_refs": [s["id"] for s in sources]}
    refs = [str(goal.baseline_id), *(src["id"] for src in sources)]
    if op == "reply":
        schema = questions.Reply
        refs.append(str(job["internal_id"]))
        body["question"] = questions.reply_context(tx, task)
        prompt = ("只回答这项求证。refs 必须从 allowed_refs 逐字复制。每个 id 都要在 spans 中给出所见原文的 id、first 和 last。"
                  "围绕 question.fact 与对应的验收项，分别说明资料要求和当前实现。"
                  "证据已回答该事实时，unresolved 为空数组，其他待测风险写入 conclusion。"
                  "若该事实缺少明确证据，必须填写 unresolved，不要从常见做法猜测。"
                  "如果材料冲突，conflict 为 true。不得申请额外权限。")
        if body["question"]["round"] == 2:
            prompt += ("这是最后一轮。对照原文复查 question.unresolved 中仍影响该事实的分歧，"
                       "不要扩展问题，也不要把上轮意见当成证据。仍无依据时明确指出需要人决定的内容。")
    else:
        schema = Finding
        step = dispatch.current_step(tx, task["id"])
        peers = plan.candidates(tx, goal, "investigate")
        previous = dispatch.predecessors(tx, task["id"])
        answers = dispatch.require_provenance(tx, task["id"])
        excluded = questions._reviewers(tx,task["id"]) | {task["executor_id"]}
        body.update(purpose=step["purpose"], reason=step["reason"],
                    peers=[str(c.actor_id) for c in peers if c.actor_id not in excluded],
                    peer_roles={str(c.actor_id): c.capabilities for c in peers if c.actor_id not in excluded},
                    predecessors=[{"key": p["key"], "summary": p["summary"],
                                   "refs": list(map(str, p["refs"]))} for p in previous],
                    answers=answers, changes=replan.context(tx, task["id"]))
        refs.extend(str(p["output_id"]) for p in previous)
        refs.extend(str(item["id"]) for item in answers)
        prompt = ({"investigate": "调查影响范围，提出具体证据和测试建议。使用 observed。",
                   "synthesize": "根据每份调查汇总影响和测试建议。使用 observed。",
                   "challenge": "独立核对上游证据。使用 verified 或 returned，退回时列出直接上游 rework_keys。"}[op]
                  + "仅限只读分析，不能声称已执行代码或发布。refs 是非空数组，仅从 allowed_refs 逐字复制有效 UUID。"
                    "不能用 input_refs 中的基线、上游产物、问题或答复编号代替原文引用。"
                    "check_ids 必须原样复制 expected_check_ids 中的整数。需要求证时先按目标约定问同伴，有 answers 则参考答复，"
                    "answers 包含本任务和上游的有效答复。不要重复询问已解决的问题，已声明待查的事实保留为风险。"
                    "区分验收要求与当前实现。已有明确约定而实现可能不满足时，写明差距、未知项和验证建议。"
                    "只有缺失事实会改变验收判断或妨碍本次结论时才求证。一次只问一个事实，避免附带其他实现问题。"
                    "需要求证时 verdict 设为 needs_evidence，gaps 只填一项，fact 为简短的缺失事实编号，"
                    "candidates 从 peers 逐字复制，注明影响和已查的 refs。除非请求原分享者澄清已有分享，"
                    "share_ref 必须省略或为 null。仅独立核对者退回时填写 rework_keys。")
    if correction:
        prompt += "前次结果无效。请严格使用当前角色对应的字段和允许的引用，核对 UUID 和数字类型，不能增加动作。"
    alias = tx.execute("SELECT model_alias FROM agent_configs WHERE actor_id=%s", (task["executor_id"],)).fetchone()
    return ModelCall(goal.org_id, "goal_" + op, prompt, tuple(refs), body, schema.model_json_schema(),
                     alias["model_alias"]), schema


def _block(tx, task, reason):
    handoff.stop(tx, task, "blocked", task["executor_id"], reason)


def _prepare(tx, lease, correction, operation_id):
    task = handoff.live_task(tx, lease)
    if not task:
        return None
    pending = tx.execute(
        """SELECT 1 FROM goal_step_calls s JOIN goal_request_calls c USING (operation_id)
           WHERE task_id=%s AND log_id IS NULL""", (task["id"],),
    ).fetchone()
    if pending:
        _block(tx, task, "上一次请求结果不明，请先核对，系统不会重复调用")
        return None
    job = dispatch.execution(tx, task["id"])
    if not reserve_call(tx, lease, "model", command_id=operation_id):
        return None
    if not service.reserve_model(tx, task["brief_id"], operation_id):
        handoff.stop(tx, task, "paused", task["executor_id"], "目标模型调用已达上限", outcome="budget")
        return None
    if not reserve_call(tx, lease, "project_read", command_id=uuid5(operation_id, "read")):
        raise HTTPException(409, "读取授权已失效")
    tx.execute("INSERT INTO goal_step_calls(operation_id,task_id,epoch) VALUES(%s,%s,%s)",
               (operation_id, task["id"], lease.epoch))
    call, schema = _request(tx, task, job, correction)
    return task, job, call, schema


def execute(transaction, model: ModelPort, lease: handoff.Lease):
    with transaction() as tx:
        job = dispatch.execution(tx, lease.task_id)
    if job["operation"] == "replan":
        return replan.execute(transaction, model, lease)
    actor = Actor(lease.executor_id, lease.org_id, "org_agent", None)
    correction = False
    for attempt in range(2):
        operation = uuid5(lease.task_id, f"{lease.epoch}/{attempt}")
        try:
            with transaction() as tx:
                prepared = _prepare(tx, lease, correction, operation)
                if not prepared:
                    return
        except HTTPException as exc:
            with transaction() as tx:
                if current := handoff.live_task(tx, lease):
                    _block(tx, current, str(exc.detail))
            return
        task, job, call, schema = prepared
        response, reason = None, None
        try:
            response = model.complete(call)
        except ModelError as exc:
            response, reason = exc.result, exc.reason
        except (TimeoutError, OSError, RuntimeError, ValueError):
            reason = "unavailable"
        with transaction() as tx:
            lock_organization(tx, actor.org_id)
            live = handoff.live_task(tx, lease, completing=True)
            if not live:
                reason = "authorization_changed"
            elif not reason:
                try:
                    value = schema.model_validate(response.output)
                    visible = {UUID(item["id"]): item["last"] for item in call.inputs["sources"]}
                    _validate(job, value, visible)
                    if digest(call.inputs) != digest(_request(tx, live, job, correction)[0].inputs):
                        reason = "authorization_changed"
                except ValidationError as exc:
                    fields = set(schema.model_fields) | set(questions.Gap.model_fields)
                    location = [str(k) for k in exc.errors()[0]["loc"] if k in fields or isinstance(k,int)]
                    correction = {"field": ".".join(location), "error": "请核对字段类型、长度、枚举和必填值"}
                    reason = "invalid_response"
                except (ValueError, HTTPException):
                    correction = {"error": "请核对角色、证据行段及验收编号"}
                    reason = "invalid_response"
            log_id = log_call(tx, actor, task["project_id"], call, response, reason=reason,
                              simulated=model.simulated, task_id=lease.task_id)
            service.finish_model(tx, task["brief_id"], operation, log_id)
            if not live:
                _late(tx, lease, log_id)
                return
            if not reason:
                try:
                    with tx.transaction():
                        if job["operation"] == "reply":
                            questions.answer(tx, lease, job["internal_id"], value)
                        else:
                            submit(tx, lease, value, call_id=log_id)
                    return
                except (HTTPException, ValueError):
                    reason = "invalid_response"
                    correction = {"error": "当前动作不可用，请核对求证权限、重复问题与退回对象"}
                    tx.execute("UPDATE model_calls SET status='blocked',reason=%s WHERE id=%s", (reason,log_id))
            if reason != "invalid_response" or attempt:
                _block(tx, live, "模型请求失败、授权变化或结果缺乏有效依据，请核对后重试")
                return
            if not correction:
                correction = {"error": "请按要求输出完整且有效的 JSON"}
