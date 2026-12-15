"""Validate the complete proposal before making any node claimable."""
from graphlib import CycleError, TopologicalSorter
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from worklore.agents.registry import eligible_agents
from worklore.db import Tx
from worklore.identity.policy import project_scope
from worklore.identity.session import lock_organization

ROLES = {"implement": "engineering", "prepare_checks": "testing", "verify": "testing", "deliver": "coordinator"}
NEEDS = {"implement": set(), "prepare_checks": set(), "verify": {"implement", "prepare_checks"}, "deliver": {"verify"}}
TOOLS = {"engineering": {"project_read", "propose_change"}, "testing": {"project_read", "run_checks"},
         "coordinator": {"project_read"}}
LABELS = {"implement": "实现变更", "prepare_checks": "准备回归用例", "verify": "独立验证", "deliver": "审批与交付",
          "baseline": "整理基线", "plan": "提出分工", "personal": "助理起草", "notes": "整理交付说明"}
STATES = {"ready": "可接手", "waiting": "等待依赖", "offered": "待接手", "running": "执行中",
          "paused": "已暂停", "cancelled": "已取消", "blocked": "已阻塞", "done": "已完成",
          "reassign": "待改派", "approved": "已批准，待交付"}


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    kind: Literal["implement", "prepare_checks", "verify", "deliver"]
    depends_on: list[str]
    executor_id: UUID
    responsible_id: UUID


class TaskGraph(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline_id: UUID
    nodes: list[Node] = Field(min_length=4, max_length=4)


def candidates(tx: Tx, project_id: UUID, capability: str):
    result = []
    for actor in eligible_agents(tx, project_id, capability):
        config = tx.execute("SELECT tools FROM agent_configs WHERE actor_id=%s FOR SHARE", (actor.id,)).fetchone()
        if config and TOOLS[capability].issubset(config["tools"]):
            result.append(actor)
    return result


def current_baseline(tx, baseline_id):
    row = tx.execute(
        """SELECT v.*, b.title FROM baselines v JOIN briefs b ON b.id=v.brief_id
           WHERE v.id=%s AND v.version=b.baseline_version AND b.workflow='wl128' FOR SHARE OF b""", (baseline_id,)
    ).fetchone()
    if not row:
        raise HTTPException(409, "需求版本已变更，请重新分工")
    return row


def validate(nodes: list[Node]) -> None:
    deps = {n.key: set(n.depends_on) for n in nodes}
    if deps.keys() != NEEDS.keys() or any(
        n.key != n.kind or len(deps[n.key]) != len(n.depends_on) or deps[n.key] - deps.keys() for n in nodes
    ):
        raise HTTPException(422, "任务名称或依赖不完整")
    try:
        tuple(TopologicalSorter(deps).static_order())
    except CycleError:
        raise HTTPException(422, "任务依赖成环") from None
    actors = {n.key: n.executor_id for n in nodes}
    if deps != NEEDS or actors["implement"] in (actors["verify"], actors["prepare_checks"]):
        raise HTTPException(422, "实现、用例准备和独立验证必须遵守分工与先后顺序")


def accept_graph(tx: Tx, graph: TaskGraph, *, call_id: UUID | None = None) -> list[UUID]:
    validate(graph.nodes)
    org = tx.execute("SELECT org_id FROM baselines WHERE id=%s", (graph.baseline_id,)).fetchone()
    if not org:
        raise HTTPException(404, "基线不可用")
    lock_organization(tx, org["org_id"])
    base = current_baseline(tx, graph.baseline_id)
    project = base["project_id"]
    for node in graph.nodes:
        project_scope(tx, base["org_id"], node.responsible_id, project, "share")
        if node.executor_id not in {a.id for a in candidates(tx, project, ROLES[node.kind])}:
            raise HTTPException(403, "执行者缺少项目授权或工具")
    if tx.execute("SELECT 1 FROM tasks WHERE baseline_id=%s", (base["id"],)).fetchone():
        raise HTTPException(409, "本版本已经分工")
    ids = []
    for node in graph.nodes:
        reason = {"verify": "等待实现、回归用例和覆盖确认", "deliver": "等待独立验证与人工审批"}.get(node.kind)
        row = tx.execute(
            """INSERT INTO tasks (org_id,project_id,brief_id,baseline_id,kind,depends_on,executor_id,
                       responsible_id,state,reason,plan_call_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (base["org_id"], project, base["brief_id"], base["id"], node.kind, node.depends_on,
             node.executor_id, node.responsible_id, "waiting" if reason else "ready", reason, call_id),
        ).fetchone()
        ids.append(row["id"])
    return ids
