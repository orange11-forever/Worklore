from typing import Annotated, Literal
from uuid import UUID

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from worklore.goals.routes import _session
from worklore.identity.commands import Command
from worklore.identity.session import check_org_write

from . import service, tree

LABELS = {
    "develop": "实现中",
    "regress": "独立设计回归",
    "check": "正在验证",
    "verified": "待确认覆盖",
    "requested": "待审核",
    "deliver": "交付中",
    "delivered": "已交付",
    "cancelled": "已取消",
    "rejected": "已拒绝",
    "blocked": "已阻塞",
    "coverage": "请复核用例",
    "environment": "请配置人核对环境",
    "exhausted": "修正次数已用完",
    "owner": "待负责人裁决",
    "unknown": "待对账",
    "preview": "未验证",
}


class FormData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    csrf_token: str
    context_version: int
    command_id: UUID
    expected_version: int = Field(ge=1)
    action: Literal[
        "start",
        "request",
        "approve",
        "reject",
        "reconcile",
        "cancel",
        "sync",
        "repair",
        "share_summary",
        "withdraw_summary",
    ]
    plan_id: UUID
    engine: Literal["builtin", "codex"] = "builtin"
    developer: UUID | None = None
    tester: UUID | None = None
    reviewer: UUID | None = None
    destination: Literal["preview", "local", "github"] = "preview"
    branch: str = Field(default="", max_length=100)
    coverage: str = ""
    title: str = Field(default="", max_length=180)
    body: str = Field(default="", max_length=4000)
    poll: Literal["yes", ""] = ""
    allow_repair: Literal["yes", ""] = ""
    feedback_id: UUID | None = None
    confirm_scope: Literal["yes", ""] = ""
    repair_note: str = Field(default="", max_length=600)


def panel(tx, actor, brief):
    from . import feedback

    try:
        ctx = service.context(tx, actor, brief)
    except (ValueError, HTTPException):
        return {}
    j = ctx.job
    observation = feedback.latest(tx, j)
    return {
        "dev": ctx,
        "job": j,
        "dev_labels": LABELS,
        "viewer": actor.id,
        "observation": observation,
        "feedback_summary": feedback.summary(observation["payload"]) if observation else None,
        "share_preview": feedback.share_text(ctx, observation) if observation else None,
        "diagnosis": feedback.diagnosis(observation["payload"]) if observation else None,
        "can_repair": feedback.can_repair(j, observation),
        "developers": [p for p in ctx.agents.values() if service.capable(p, "engineering")],
        "testers": [p for p in ctx.agents.values() if service.capable(p, "testing")],
        "reviewers": [p for p in ctx.reviewers.values() if p["id"] != actor.id or ctx.policy.self_review],
        "diffs": tree.diff(ctx.files, service.changes(ctx)) if j else {},
        "runs": tx.execute(
            """SELECT r.*,a.display_name,m.simulated FROM development_runs r
                      JOIN actors a ON a.id=r.actor_id LEFT JOIN model_calls m ON m.id=r.call_id
                      WHERE job_id=%s ORDER BY started_at""",
            (j["id"],),
        ).fetchall()
        if j
        else [],
    }


def register(app):
    path = "/goals/{brief_id}/development"

    @app.post(path)
    def update(request: Request, brief_id: UUID, form: Annotated[FormData, Form()]):
        try:
            with app.state.transaction() as tx:
                actor = check_org_write(tx, request, form.csrf_token).actor
                ctx = service.context(tx, actor, brief_id)
                if form.plan_id != ctx.plan["id"]:
                    raise HTTPException(409, "已调整计划")
                command = Command.prepare(
                    actor,
                    form.command_id,
                    "development." + form.action,
                    [brief_id, form.model_dump(exclude={"csrf_token"})],
                )
                if not command.replay(tx):
                    if form.action == "start":
                        service.start(tx, actor, ctx, form)
                    else:
                        service.control(tx, actor, ctx, form)
                    command.record(tx, form.plan_id, form.expected_version, {})
        except ValueError:
            raise HTTPException(422, "请核对开发配置和分支名称") from None
        return RedirectResponse(f"/goals/{brief_id}#development", 303)

    @app.get(path + "/patch")
    def patch(request: Request, brief_id: UUID):
        with app.state.transaction() as tx:
            actor = _session(tx, request).actor
            try:
                ctx = service.context(tx, actor, brief_id)
            except ValueError:
                raise HTTPException(409, "配置已变化") from None
            if not ctx.job or not ctx.job["code"]:
                raise HTTPException(404, "没有可导出的差异")
            prefix = (
                "已验证" if ctx.job["state"] in ("verified", "requested", "deliver", "delivered") else "未验证"
            )
            body = (
                prefix
                + " · "
                + ctx.snapshot["commit_sha"]
                + "\n\n"
                + "".join(tree.diff(ctx.files, service.changes(ctx)).values())
            )
            return Response(
                body,
                media_type="text/plain",
                headers={
                    "Cache-Control": "no-store",
                    "Content-Disposition": f'attachment; filename="worklore-{ctx.job["state"]}.patch"',
                },
            )
