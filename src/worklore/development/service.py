"""An explicit development mandate layered over a completed, still-valid goal plan."""

from dataclasses import dataclass
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.goals import dispatch, replan
from worklore.goals.operations import goal_for
from worklore.goals.scope import authority, digest, unavailable
from worklore.identity.accounts import Actor
from worklore.identity.commands import expect_version
from worklore.identity.policy import project_scope
from worklore.sources import catalog, sync

from . import execution, tree


@dataclass
class Context:
    goal: object
    plan: dict
    binding: catalog.Binding
    snapshot: dict
    policy: execution.Policy
    files: dict
    findings: list
    agents: dict
    reviewers: dict
    job: dict | None


def context(tx, actor, brief):
    goal = goal_for(tx, actor, brief)
    if not any(r.kind == "file" for r in goal.refs):
        raise unavailable()
    plan = tx.execute(
        "SELECT * FROM goal_plans WHERE baseline_id=%s AND is_current", (goal.baseline_id,)
    ).fetchone()
    if not plan or replan.open_triggers(tx, goal.baseline_id):
        raise unavailable()
    rows = tx.execute(
        """SELECT s.key,t.id,t.state,f.summary,f.verdict FROM goal_steps s
            JOIN tasks t ON t.id=s.task_id LEFT JOIN goal_findings f ON f.id=t.output_id AND f.task_id=t.id
            WHERE s.plan_id=%s ORDER BY s.key""",
        (plan["id"],),
    ).fetchall()
    if not rows or any(r["state"] != "done" or r["verdict"] not in ("observed", "verified") for r in rows):
        raise unavailable()
    for row in rows:
        dispatch.require_provenance(tx, row["id"])
    snapshot = tx.execute(
        """SELECT s.*,b.alias,b.config_digest FROM source_bindings b
          JOIN source_snapshots s ON s.id=b.snapshot_id AND s.binding_version=b.version
          WHERE b.org_id=%s AND b.project_id=%s AND b.status IN ('ready','partial') AND b.state='enabled'""",
        (actor.org_id, goal.project_id),
    ).fetchone()
    if not snapshot:
        raise unavailable()
    binding = catalog.configuration(actor.org_id, goal.project_id, snapshot["alias"])
    if not binding.development or binding.fingerprint != snapshot["config_digest"]:
        raise unavailable()
    policy = execution.Policy.model_validate(binding.development, strict=True)
    files = {
        r["resource"]: r["body"]
        for r in tx.execute(
            "SELECT resource,body FROM evidence_versions WHERE id=ANY(%s) AND kind='file'",
            ([r.id for r in goal.refs],),
        )
    }
    agents = {}
    reviewers = {}
    for person in tx.execute(
        """SELECT a.id,a.kind,a.display_name,c.tools,c.model_alias
        FROM source_readers r JOIN actors a ON r.actor_id=a.id
        LEFT JOIN agent_configs c ON a.id=c.actor_id WHERE r.binding_id=%s AND a.enabled""",
        (snapshot["binding_id"],),
    ).fetchall():
        key = person["id"]
        member = Actor(key, actor.org_id, person["kind"], None)
        try:
            stamp = sync.access(tx, member, goal.project_id)["identity"]
            person["grants"] = stamp["grants"]
            if member.kind == "human":
                project_scope(tx, actor.org_id, key, goal.project_id, "review")
                reviewers[key] = person
            elif key in goal.agents:
                agents[key] = person
        except HTTPException:
            continue
    job = tx.execute("SELECT * FROM development_jobs WHERE plan_id=%s FOR UPDATE", (plan["id"],)).fetchone()
    ctx = Context(goal, plan, binding, snapshot, policy, files, rows, agents, reviewers, job)
    if job and mandate(tx, ctx, job) != job["mandate"]:
        raise unavailable()
    return ctx


def capable(person, role):
    return (
        person
        and role in person["grants"]
        and {"project_read", "propose_change" if role == "engineering" else "run_checks"}
        <= set(person["tools"])
    )


def mandate(tx, ctx, j):
    g = ctx.goal
    owner = Actor(j["owner_id"], g.org_id, "human", None)
    project_scope(tx, g.org_id, owner.id, g.project_id, "manage_members")
    dev = ctx.agents.get(j["developer"])
    test = ctx.agents.get(j["tester"])
    reviewer = ctx.reviewers.get(j["reviewer"])
    if (
        not reviewer
        or not capable(dev, "engineering")
        or not capable(test, "testing")
        or dev == test
        or j["reviewer"] == owner.id
        and not ctx.policy.self_review
    ):
        raise unavailable()
    if j["engine"] == "codex" and not ctx.policy.codex:
        raise unavailable()
    if j["destination"] != "preview":
        tree.branch_name(j["branch"])
        if j["branch"] == ctx.binding.ref or j["destination"] != ctx.snapshot["origin"]:
            raise unavailable()
        if j["destination"] == "local" and not ctx.policy.local:
            raise unavailable()
        if j["destination"] == "github":
            raise unavailable()
    return digest(
        [
            ctx.binding.fingerprint,
            ctx.snapshot["id"],
            ctx.plan["id"],
            g.scope_digest,
            authority(tx, owner, g.project_id),
            owner.id,
            dev,
            test,
            reviewer,
            j["engine"],
            j["destination"],
            j["branch"],
        ]
    )


def start(tx, actor, ctx, form):
    project_scope(tx, actor.org_id, actor.id, ctx.goal.project_id, "manage_members")
    if ctx.job or form.plan_id != ctx.plan["id"]:
        raise HTTPException(409, "计划已变化或已启动")
    row = form.model_dump() | {"owner_id": actor.id}
    proof = mandate(tx, ctx, row)
    tx.execute(
        """INSERT INTO development_jobs(org_id,baseline_id,plan_id,owner_id,developer,tester,reviewer,
               engine,destination,branch,mandate,state) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'develop')""",
        (
            actor.org_id,
            ctx.goal.baseline_id,
            form.plan_id,
            actor.id,
            form.developer,
            form.tester,
            form.reviewer,
            form.engine,
            form.destination,
            form.branch,
            proof,
        ),
    )


def changes(ctx):
    j = ctx.job
    code = execution.Patch.model_validate(j["code"]).files() if j["code"] else {}
    suite = execution.Suite.model_validate(j["suite"]).files() if j["suite"] else {}
    return code | suite


def approval(ctx):
    j = ctx.job
    return {
        "source": ctx.binding.alias,
        "repository": ctx.binding.github,
        "base": ctx.snapshot["commit_sha"],
        "ref": ctx.binding.ref,
        "branch": j["branch"],
        "destination": j["destination"],
        "candidate": j["candidate"],
        "mandate": j["mandate"],
        "evidence": digest([j["code"], j["suite"], j["report"]]),
        "owner": str(j["owner_id"]),
        "reviewer": str(j["reviewer"]),
        "self_review": j["owner_id"] == j["reviewer"],
    }


def control(tx, actor, ctx, form):
    j = ctx.job
    if not j:
        raise unavailable()
    expect_version(j["version"], form.expected_version)
    action = form.action
    owner = actor.id == j["owner_id"]
    if owner and action == "cancel" and j["state"] in ("develop", "regress", "check", "verified", "requested"):
        state = "cancelled"
    elif (
        owner
        and action == "request"
        and j["state"] == "verified"
        and j["destination"] != "preview"
        and form.coverage == "yes"
    ):
        state = "requested"
        request = approval(ctx) | {"operation": str(uuid4())}
        tx.execute(
            "INSERT INTO development_reviews(job_id,version,approval) VALUES (%s,%s,%s)",
            (j["id"], j["version"], Jsonb(request)),
        )
        tx.execute("UPDATE development_jobs SET approval=%s WHERE id=%s", (Jsonb(request), j["id"]))
    elif actor.id == j["reviewer"] and action in ("approve", "reject") and j["state"] == "requested":
        if j["approval"] != approval(ctx) | {"operation": j["approval"]["operation"]}:
            raise unavailable()
        state = "deliver" if action == "approve" else "rejected"
    elif owner and action == "reconcile" and j["state"] == "unknown":
        state = "deliver"
    else:
        raise HTTPException(409, "请核对当前状态、覆盖确认和指定审核人")
    if j["state"] == "requested":
        tx.execute(
            """UPDATE development_reviews SET decision=%s,decided_at=clock_timestamp()
                  WHERE job_id=%s AND approval=%s AND decision IS NULL""",
            (action, j["id"], Jsonb(j["approval"])),
        )
    tx.execute(
        """UPDATE development_jobs SET state=%s,version=version+1,reason='',updated_at=clock_timestamp(),
                  running=NULL,deadline=NULL
                  WHERE id=%s""",
        (state, j["id"]),
    )


def inbox(tx, actor):
    result = []
    for row in tx.execute(
        """SELECT j.id,b.brief_id FROM development_jobs j JOIN baselines b ON b.id=j.baseline_id
        WHERE j.org_id=%s AND ((j.state='requested' AND j.reviewer=%s) OR
          (j.state IN ('owner','coverage','exhausted','environment','verified','unknown') AND j.owner_id=%s))""",
        (actor.org_id, actor.id, actor.id),
    ).fetchall():
        try:
            ctx = context(tx, actor, row["brief_id"])
            if ctx.job and ctx.job["id"] == row["id"]:
                result.append(
                    {
                        "category": "待决策",
                        "title": ctx.goal.goal[:100],
                        "label": {"requested": "审核开发交付", "environment": "核对执行环境与测试配置"}.get(
                            ctx.job["state"], "查看开发结果"
                        ),
                        "url": f"/goals/{row['brief_id']}#development",
                    }
                )
        except (HTTPException, ValueError):
            continue
    return result
