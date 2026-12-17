"""Two bounded model passes. Only vetted lines may support factual claims."""
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from worklore.agents.ports import ModelCall, ModelError, ModelPort, log_call
from worklore.identity.session import lock_organization
from worklore.sources.content import SECRET
from worklore.sources.sync import fragments

from . import service
from .contracts import GoalQuery, WriteRequest

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Line = Annotated[int, Field(strict=True, ge=1)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Range(Strict):
    id: UUID
    first: Line
    last: Line


class Selection(Strict):
    ranges: list[Range] = Field(max_length=12)


class Claim(Range):
    text: Text


class Analysis(Strict):
    goal: Text
    facts: list[Claim] = Field(max_length=50)
    impact: list[Claim] = Field(max_length=50)
    hypotheses: list[Text] = Field(max_length=20)
    questions: list[Text] = Field(max_length=10)
    checks: list[Text] = Field(max_length=50)
    missing: list[Text] = Field(max_length=20)


@dataclass(frozen=True)
class GoalAnswer:
    request_id: UUID
    brief_id: UUID | None
    result: Analysis | None
    call_ids: tuple[UUID, ...]
    replay: bool = False


def _index(tx, refs):
    counts = {r["id"]: len(r["body"].splitlines()) for r in tx.execute(
        "SELECT id,body FROM evidence_versions WHERE id=ANY(%s)", ([r.id for r in refs],))}
    return [{"id": str(r.id), "name": r.resource, "kind": r.kind, "revision": r.revision,
             "lines": counts[r.id], "captured_at": r.captured_at.isoformat()} for r in refs]


def _extract(tx, actor, refs, selection):
    by_id = {r.id: r for r in refs}
    if not {r.id for r in refs if r.kind == "issue"} <= {span.id for span in selection.ranges}:
        raise ValueError
    result, size = [], 0
    for span in selection.ranges:
        if span.id not in by_id:
            raise ValueError
        ref = by_id[span.id]
        try:
            body = fragments(tx, actor, ref, span.first, span.last)
        except HTTPException as exc:
            if exc.status_code == 422:
                raise ValueError from None
            raise
        size += len(body.encode())
        if size > 24576:
            raise ValueError
        result.append(span.model_dump(mode="json") | {"name": ref.resource, "text": body})
    return result


def _validate(answer, spans, mode):
    serialized = answer.model_dump_json()
    if "\\u0000" in serialized or SECRET.search(serialized) or len(serialized) > 48000:
        raise ValueError
    if (mode == "propose" and not answer.checks) or len(set(answer.checks)) != len(answer.checks):
        raise ValueError
    for claim in answer.facts + answer.impact:
        if not any(str(claim.id) == span["id"] and span["first"] <= claim.first <= claim.last <= span["last"]
                   for span in spans):
            raise ValueError
    if mode == "ask" and not (answer.facts or answer.impact or answer.missing or answer.questions):
        raise ValueError
    return answer


def _make_call(row, query, sources, stage, correcting):
    schema, prompt = {
        "goal_select": (Selection, ("只选择必要的资料行号。第一行编号为1，每段不超过80行，总量24 KiB。"
                         "包含所选 Issue。可以选择空数组，不得请求目录以外的内容。")),
        "goal_analyze": (Analysis, ("根据问题和获准片段分析。goal 简述需求。用 facts 逐条回答，impact 列出影响点。"
                         "每项只引用实际片段内的 id 和行号。hypotheses 写假设，questions 只放阻止确认的分歧，"
                         "checks 列出可测试的验收要求，missing 指出缺失信息。严禁执行动作或虚构依据。")),
    }[stage]
    if stage == "goal_analyze" and query.mode == "propose":
        prompt += ("先区分验收要求和实现现状。资料足以写出验收要求时，未查清的实现细节列入 missing，留给后续调查。"
                   "如果不同解释会改变交付范围、授权或验收结果，且现有资料无法判断，必须在 questions 中请求澄清。")
    if correcting:
        prompt += "上次结构、引用或长度不合要求。请重新核对可见编号、字段及范围。"
    return ModelCall(row["org_id"], stage, prompt,
                     tuple(str(item["id"]) for item in sources),
                     {"mode": query.mode, "text": query.text,
                      ("index" if stage == "goal_select" else "fragments"): sources},
                     schema.model_json_schema(), row["authority"]["model"])


def run(transaction: Callable, model: ModelPort, write: WriteRequest, query: GoalQuery, *,
        check_session=None) -> GoalAnswer:
    def check(tx):
        if check_session and check_session(tx) != write.actor:
            raise HTTPException(409, "会话已变更")

    with transaction() as tx:
        check(tx)
        row, agent, refs, replay = service.begin(tx, write, query)
        if replay:
            ids = tx.execute("SELECT log_id FROM goal_request_calls WHERE request_id=%s", (row["id"],))
            return GoalAnswer(row["id"], row["brief_id"], None, tuple(r["log_id"] for r in ids), True)
        sources = _index(tx, refs)

    calls = []
    stage, corrected, retry = "goal_select", False, False
    try:
        for sequence in range(3):
            op = uuid5(row["id"], str(sequence))
            with transaction() as tx:
                check(tx)
                service.recheck(tx, row, write.actor, agent, refs)
                if not service.reserve_model(tx, row["brief_id"], op, request_id=row["id"]):
                    raise HTTPException(409, "本目标的模型调用额度已用完")
            call = _make_call(row, query, sources, stage, retry)
            reason, result, failure = None, None, None
            try:
                result = model.complete(call)
            except ModelError as exc:
                result, reason = exc.result, exc.reason
            except (TimeoutError, OSError, RuntimeError, ValueError):
                reason = "unavailable"
            with transaction() as tx:
                lock_organization(tx, agent.org_id)
                try:
                    check(tx)
                    service.recheck(tx, row, write.actor, agent, refs)
                    if not reason:
                        if stage == "goal_select":
                            selected = Selection.model_validate(result.output)
                            sources = _extract(tx, write.actor, refs, selected)
                        else:
                            answer = _validate(Analysis.model_validate(result.output), sources, query.mode)
                except (ValidationError, ValueError):
                    reason = "invalid_response"
                except HTTPException as exc:
                    failure, reason = exc, "authorization_changed"
                log_id = log_call(tx, agent, query.project_id, call, result, reason=reason, simulated=model.simulated)
                calls.append(log_id)
                service.finish_model(tx, row["brief_id"], op, log_id)
                if not reason and stage == "goal_analyze":
                    if query.mode == "propose":
                        service.save_proposal(tx, row, query, answer, log_id)
                    tx.execute("UPDATE goal_requests SET status='completed' WHERE id=%s", (row["id"],))
                    return GoalAnswer(row["id"], row["brief_id"], answer, tuple(calls))
            if failure:
                raise failure
            if reason:
                if reason == "invalid_response" and not corrected:
                    corrected, retry = True, True
                    continue
                raise HTTPException(409, "模型未能给出有效结果，请核对配置、额度或引用范围")
            stage, retry = "goal_analyze", False
        raise HTTPException(409, "分析未完成")
    except HTTPException:
        with transaction() as tx:
            tx.execute("UPDATE goal_requests SET status='blocked' WHERE id=%s AND status='pending'", (row["id"],))
        raise
