"""Coordinator suggestions never grant a role or a new action."""
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from worklore.agents.ports import ModelCall, ModelError, ModelPort, log_call
from worklore.agents.runtime import fail, preparation, reserve_call
from worklore.briefs.baseline import (
    Baseline,
    BaselineDraft,
    brief_scope,
    save_draft,
    selected_copies,
)
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import project_scope
from worklore.identity.session import check_org_write
from worklore.projects.access import eligible_members
from worklore.tasks.graph import (
    ROLES,
    Node,
    TaskGraph,
    accept_graph,
    candidates,
    validate,
)
from worklore.tasks.handoff import complete


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nodes: list[Node] = Field(min_length=4, max_length=4)


@dataclass(frozen=True)
class Assignment:
    coverage_owner: UUID
    reviewer: UUID
    technical_owner: UUID

    def check(self, tx, org, project):
        for human, capability in [(self.coverage_owner, "manage_members"), (self.reviewer, "review"),
                                  (self.technical_owner, "technical")]:
            project_scope(tx, org, human, project, capability)


def _baseline_input(project_id: UUID, shares: list[UUID], *, tx, agent, alias):
    copies = selected_copies(tx, agent.org_id, project_id, shares)
    return ModelCall(agent.org_id, "baseline", "只依据所选项目副本归纳目标和逐条验收项，保留条件与预期结果。",
                     tuple(map(str, shares)), {"shares": copies}, BaselineDraft.model_json_schema(), alias)


def _graph_input(baseline: Baseline, *, tx, owner, alias):
    options = {kind: [str(a.id) for a in candidates(tx, baseline.project_id, role)]
               for kind, role in ROLES.items()}
    if not all(options.values()) or not any(
        set(options["verify"]) - {dev} for dev in options["implement"]
    ):
        raise HTTPException(409, "待配置，请为研发与独立测试分配不同的智能体和所需工具")
    humans = [str(h["actor_id"]) for h in eligible_members(tx, owner, baseline.project_id, "share")]
    return ModelCall(
        baseline.org_id, "plan",
        "按基线选择执行者和真人责任人。每项 key 等于 kind。implement 和 prepare_checks 无依赖，"
        "verify 依赖这两项，deliver 依赖 verify。实现与测试、验证必须由不同智能体承担。不得新增权限。",
        (str(baseline.id),), {"goal": baseline.goal, "checks": baseline.checks,
                              "executor_ids": options, "responsible_ids": humans},
        Proposal.model_json_schema(), alias,
    )


def propose_baseline(project_id: UUID, shares: list[UUID], model: ModelPort, *, call: ModelCall) -> BaselineDraft:
    if call.role != "baseline" or call.input_refs != tuple(map(str, shares)):
        raise HTTPException(409, "分享范围已改变")
    return BaselineDraft.model_validate(model.complete(call).output)


def plan_tasks(baseline: Baseline, model: ModelPort, *, call: ModelCall) -> TaskGraph:
    if call.role != "plan" or call.input_refs != (str(baseline.id),):
        raise HTTPException(409, "基线已改变")
    proposal = Proposal.model_validate(model.complete(call).output)
    validate(proposal.nodes)
    return TaskGraph(baseline_id=baseline.id, nodes=proposal.nodes)


class Attempt:
    """Keep provider accounting even when domain validation rejects the output."""
    def __init__(self, model):
        self.model = model
        self.simulated = model.simulated
        self.result = None

    def complete(self, call):
        self.result = self.model.complete(call)
        return self.result


def coordinator(tx, project_id):
    choices = candidates(tx, project_id, "coordinator")
    if not choices:
        raise HTTPException(409, "待配置，请给项目协调智能体授权读取项目资料")
    agent = choices[0]
    config = tx.execute(
        """SELECT c.model_alias,a.version FROM agent_configs c JOIN actors a ON a.id=c.actor_id
           WHERE c.actor_id=%s""", (agent.id,),
    ).fetchone()
    return agent, config


def run_proposal(request, csrf, brief_id, expected, command_id, *, shares=None, assignment=None):
    """Commit the reservation before contacting the provider. Recheck the same authority on return."""
    app = request.app.state
    role = "baseline" if shares is not None else "plan"
    with app.transaction() as tx:
        actor = check_org_write(tx, request, csrf).actor
        brief, project = brief_scope(tx, actor, brief_id)
        dest = f"/projects/{project['id']}#brief-{brief_id}"
        command = Command.prepare(actor, command_id, f"brief.{role}", [brief_id, expected, shares, assignment])
        if command.replay(tx):
            if not tx.execute(
                "SELECT 1 FROM coordinator_runs WHERE org_id=%s AND command_id=%s AND status='completed'",
                (actor.org_id, command_id),
            ).fetchone():
                raise HTTPException(409, "此请求尚未完成，请查看执行记录")
            return dest
        expect_version(brief["version"], expected)
        agent, config = coordinator(tx, project["id"])
        alias = config["model_alias"]
        lease = preparation(tx, agent, project["id"], role, brief_id, actor.id)
        if not lease or not reserve_call(tx, lease, "project_read", command_id=command_id):
            return dest
        if role == "baseline":
            call = _baseline_input(project["id"], shares, tx=tx, agent=agent, alias=alias)
        else:
            if tx.execute("SELECT 1 FROM baseline_drafts WHERE brief_id=%s AND revision=%s",
                          (brief_id, expected)).fetchone():
                raise HTTPException(409, "请先处理待确认的基线")
            assignment.check(tx, actor.org_id, project["id"])
            row = tx.execute(
                """SELECT v.* FROM baselines v WHERE brief_id=%s AND version=%s AND NOT EXISTS
                   (SELECT 1 FROM tasks t WHERE t.baseline_id=v.id)""",
                (brief_id, brief["baseline_version"]),
            ).fetchone()
            if not row:
                raise HTTPException(409, "此版本尚未确认或已经分工")
            base = Baseline.model_validate(row)
            call = _graph_input(base, tx=tx, owner=actor, alias=alias)
        command.record(tx, brief_id, expected, {"agent_id": str(agent.id), "membership": str(project["membership_id"])})
        tx.execute("INSERT INTO coordinator_runs (org_id,command_id) VALUES (%s,%s)", (actor.org_id, command_id))
    attempt = Attempt(app.model)
    reason = None
    try:
        if role == "baseline":
            proposal = propose_baseline(project["id"], shares, attempt, call=call)
        else:
            proposal = plan_tasks(base, attempt, call=call)
    except ModelError as exc:
        attempt.result, reason = exc.result, exc.reason
    except (ValidationError, HTTPException):
        reason = "invalid_response"
    failure = None
    with app.transaction() as tx:
        call_id = log_call(tx, agent, project["id"], call, attempt.result, reason=reason, simulated=attempt.simulated,
                           task_id=lease.task_id)
        if reason:
            failure = HTTPException(409, "协调模型不可用或返回了无效提案。请检查模型配置后重新发起。")
        else:
            try:
                with tx.transaction():
                    if check_org_write(tx, request, csrf).actor != actor:
                        raise HTTPException(409, "当前身份已改变")
                    current, scope = brief_scope(tx, actor, brief_id)
                    expect_version(current["version"], expected)
                    if project != scope or coordinator(tx, project["id"]) != (agent, config):
                        raise HTTPException(409, "项目授权已改变")
                    if role == "baseline":
                        if call.inputs["shares"] != selected_copies(tx, actor.org_id, project["id"], shares):
                            raise HTTPException(409, "分享内容已变更")
                        output_id = save_draft(tx, brief, proposal, shares, call_id)
                    else:
                        assignment.check(tx, actor.org_id, project["id"])
                        accept_graph(tx, proposal, call_id=call_id)
                        tx.execute(
                            """INSERT INTO workflow_assignments
                               (org_id,baseline_id,coverage_owner,reviewer,technical_owner)
                               VALUES (%s,%s,%s,%s,%s)""",
                            (actor.org_id, base.id, assignment.coverage_owner, assignment.reviewer,
                             assignment.technical_owner),
                        )
                        tx.execute("UPDATE briefs SET version=version+1 WHERE id=%s", (brief_id,))
                        output_id = call_id
                    if not complete(tx, lease, output_id):
                        raise HTTPException(409, "执行已经过期或被暂停")
            except HTTPException as exc:
                failure = exc
        if failure:
            fail(tx, lease, "协调任务未能完成，请查看授权、配置或重试")
        tx.execute("UPDATE coordinator_runs SET status=%s,call_id=%s WHERE org_id=%s AND command_id=%s",
                   ("blocked" if failure else "completed", call_id, actor.org_id, command_id))
    if failure:
        raise failure
    return dest
