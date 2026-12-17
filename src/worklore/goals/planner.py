"""One initial proposal and at most one correction, outside database transactions."""
from collections.abc import Callable
from uuid import UUID, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from worklore.agents.ports import ModelCall, ModelError, ModelPort, log_call
from worklore.identity.accounts import Actor
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import project_scope
from worklore.identity.session import lock_organization

from . import plan, service
from .analysis import _index
from .contracts import WriteRequest
from .scope import load_goal, unavailable


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: tuple[plan.Step, ...] = Field(min_length=3, max_length=48)


def _call(tx, goal, owner, correction):
    row = tx.execute("SELECT policy FROM goal_scopes WHERE baseline_id=%s", (goal.baseline_id,)).fetchone()
    agent = Actor(UUID(row["policy"]["coordinator"]), goal.org_id, "org_agent", None)
    alias = service.agent_stamp(tx, agent, goal.project_id)["alias"]
    pools = {}
    for operation, role in (("investigate", "调查"), ("synthesize", "协调"), ("challenge", "独立测试")):
        pool = plan.candidates(tx, goal, operation)
        if not pool:
            raise HTTPException(409, f"缺少具备项目读取权限的{role}智能体")
        pools[operation] = [{"actor_id": str(c.actor_id), "capabilities": list(c.capabilities),
                             "workload": c.workload, "source_ids": list(map(str, c.source_ids))} for c in pool]
    if not any(a["actor_id"] != b["actor_id"] for a in pools["synthesize"] for b in pools["challenge"]):
        raise HTTPException(409, "缺少能独立核对协调者汇总结果的测试智能体")
    if len(pools["challenge"]) == 1:
        reviewer = pools["challenge"][0]["actor_id"]
        for op in ("investigate", "synthesize"):
            pools[op] = [a for a in pools[op] if a["actor_id"] != reviewer]
    inputs = {"goal": goal.goal, "checks": list(goal.checks), "index": _index(tx, goal.refs),
              "candidates": pools, "responsible_id": str(owner.id), "correction": correction}
    prompt = ("根据目标、资料索引、能力与负担安排只读工作。每个验收项都要有调查、汇总、独立核对的依赖路径。"
              "check_ids 从 1 开始。节点 key 用英文字母开头。requires 列前置 key。只用对应候选 actor_id "
              "和给定 responsible_id，选必要的 source_ids，说明选人理由。核对者不能调查或汇总自己核对的内容。"
              "同一人可以调查多项工作。每条验收项必须从调查经过汇总到独立核对，沿途各节点都要列出对应的 check_ids。"
              "需要查证约定时，把相关文档和代码同时分给调查者。不要让每位调查者承担不相关的验收项。"
              "如有 correction，修正所示错误并重新输出完整计划。")
    return agent, ModelCall(goal.org_id, "goal_plan", prompt, tuple(str(r.id) for r in goal.refs),
                            inputs, Proposal.model_json_schema(), alias)


def propose(transaction: Callable, model: ModelPort, write: WriteRequest, baseline_id: UUID, *,
            check_session=None) -> UUID:
    actor = write.actor
    command = Command.prepare(actor, write.command_id, "goal.plan", [baseline_id, write.expected_version])

    def check(tx):
        lock_organization(tx, actor.org_id)
        if check_session and check_session(tx) != actor:
            raise HTTPException(409, "会话已变更")
        goal = load_goal(tx, actor, baseline_id)
        project = project_scope(tx, actor.org_id, actor.id, goal.project_id, "manage_members")
        service._require_preview(tx, write, goal.project_id)
        brief = service.brief_row(tx, actor, goal.brief_id)
        if saved := command.replay(tx):
            return goal, saved
        expect_version(brief["version"], write.expected_version)
        if not project["tool_call_limit"]:
            raise HTTPException(409, "本项目已暂停工具调用，请联系项目负责人")
        current = tx.execute("SELECT id,version FROM goal_plans WHERE baseline_id=%s AND is_current FOR UPDATE",
                             (baseline_id,)).fetchone()
        if current:
            from .dispatch import activate
            activate(tx, current["id"])
            command.record(tx, current["id"], current["version"], {"scope": goal.scope_digest})
            return goal, current["id"]
        return goal, None

    correction = None
    for attempt in range(2):
        op = uuid5(write.command_id, f"goal.plan/{actor.org_id}/{attempt}")
        with transaction() as tx:
            goal, current = check(tx)
            if current:
                return current
            agent, call = _call(tx, goal, actor, correction)
            if not service.reserve_model(tx, goal.brief_id, op):
                raise HTTPException(409, "请求已受理或本目标的模型调用额度已用完")
        reason = result = failure = None
        try:
            result = model.complete(call)
        except ModelError as exc:
            reason, result = exc.reason, exc.result
        except (TimeoutError, OSError, RuntimeError, ValueError):
            reason = "unavailable"

        with transaction() as tx:
            try:
                fresh, current = check(tx)
                if fresh != goal or service.agent_stamp(tx, agent, goal.project_id)["alias"] != call.model_alias:
                    raise unavailable()
                if not current and not reason:
                    proposal = Proposal.model_validate(result.output)
                    plan.validate(tx, goal, proposal.steps)
                    if any(step.responsible_id != actor.id for step in proposal.steps):
                        raise plan.InvalidPlan("请使用给定的负责人编号")
            except ValidationError as exc:
                reason = "invalid_response"
                fields = [str(k) for k in exc.errors()[0]["loc"] if isinstance(k, int) or k in plan.Step.model_fields]
                correction = {"field": ".".join(fields) or "steps", "error": "请按字段约束输出完整计划"}
            except plan.InvalidPlan as exc:
                reason, correction = "invalid_response", {"field": "steps", "error": str(exc)}
            except HTTPException as exc:
                failure, reason = exc, "authorization_changed"
            log_id = log_call(tx, agent, goal.project_id, call, result, reason=reason, simulated=model.simulated)
            service.finish_model(tx, goal.brief_id, op, log_id)
            if not failure and current:
                return current
            if not reason:
                plan_id = plan.store(tx, goal, proposal.steps, log_id, "按确认的验收项和项目资料分工")
                from .dispatch import activate
                activate(tx, plan_id)
                command.record(tx, plan_id, 1, {"scope": goal.scope_digest})
                return plan_id
        if failure:
            raise failure
        if reason != "invalid_response":
            raise HTTPException(409, "协调智能体未能生成计划，请检查模型配置")
        correction = correction or {"field": "steps", "error": "计划结构无效"}
    raise HTTPException(409, f"计划无效（{correction['field']}）：{correction['error']}")
