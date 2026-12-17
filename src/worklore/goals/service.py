"""Application transactions for goal analysis, usage reservations and confirmation."""
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import project_scope
from worklore.identity.session import lock_organization
from worklore.sources.content import SECRET
from worklore.sources.sync import check_entries

from .contracts import GoalContext, GoalQuery, GoalScope, WriteRequest
from .scope import (
    authority,
    digest,
    load_goal,
    record_source,
    resolve_refs,
    unavailable,
)


def reserve_model(tx: Tx, brief_id: UUID | None, command_id: UUID, *, request_id=None) -> bool:
    """An unfinished provider request retains its slot until its actual outcome is known."""
    if brief_id:
        row = tx.execute("SELECT * FROM goal_usage WHERE brief_id=%s FOR UPDATE", (brief_id,)).fetchone()
        if not row or row["used"] + row["reserved"] >= row["model_limit"]:
            return False
    inserted = tx.execute(
        """INSERT INTO goal_request_calls(operation_id,brief_id,request_id) VALUES (%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING operation_id""", (command_id, brief_id, request_id),
    ).fetchone()
    if not inserted:
        return False
    if brief_id:
        tx.execute("UPDATE goal_usage SET reserved=reserved+1 WHERE brief_id=%s", (brief_id,))
    return True


def finish_model(tx: Tx, brief_id: UUID | None, command_id: UUID, call_id: UUID) -> None:
    changed = tx.execute(
        """UPDATE goal_request_calls SET log_id=%s WHERE operation_id=%s AND brief_id IS NOT DISTINCT FROM %s
           AND log_id IS NULL RETURNING operation_id""", (call_id, command_id, brief_id),
    ).fetchone()
    if changed and brief_id:
        tx.execute("UPDATE goal_usage SET reserved=reserved-1,used=used+1 WHERE brief_id=%s", (brief_id,))


def agent_stamp(tx, actor, project):
    stamp = authority(tx, actor, project)
    if actor.kind != "org_agent" or "coordinator" not in stamp["grants"]:
        raise unavailable()
    stamp["alias"] = tx.execute(
        "SELECT model_alias FROM agent_configs WHERE actor_id=%s", (actor.id,),
    ).fetchone()["model_alias"]
    return stamp


def _selected(tx, actor, query):
    if len(query.refs) > 500 or len(set(query.refs)) != len(query.refs):
        raise HTTPException(422, "请选择至多 500 项不同的资料")
    ids = []
    shares = {r["id"]: r for r in tx.execute(
        """SELECT id,fields,source_version FROM project_shares
           WHERE org_id=%s AND project_id=%s AND id=ANY(%s) FOR SHARE""",
        (actor.org_id, query.project_id, list(query.refs)))}
    for key in query.refs:
        if key in shares:
            item = shares[key]
            body = "\n".join(str(v) for v in item["fields"].values())
            if SECRET.search(body):
                raise HTTPException(422, "所选资料可能包含凭据，请先移除")
            ref = record_source(tx, actor.org_id, query.project_id, "share", str(key),
                                str(item["source_version"]), body)
            ids.append(ref.id)
        else:
            ids.append(key)
    refs = resolve_refs(tx, actor, query.project_id, tuple(ids)) if ids else ()
    if any(r.kind not in ("file", "issue") for r, key in zip(refs, query.refs) if key not in shares):
        raise unavailable()
    if not query.text and not any(r.kind == "issue" for r in refs):
        raise HTTPException(422, "请输入目标或问题，或勾选一条 Issue")
    return refs


def evidence_stamp(tx, actor, project, refs):
    stamp = authority(tx, actor, project)
    if refs:
        resolve_refs(tx, actor, project, tuple(r.id for r in refs))
    ids = [r.id for r in refs if r.kind in ("file", "issue")]
    if ids:
        current = check_entries(tx, actor, project, ids)
        if current["status"] == "stale":
            raise HTTPException(409, "项目快照已过期，请重新同步")
        stamp.update(snapshot=str(current["snapshot_id"]), binding_version=current["version"])
    return stamp


def _stamp(tx, actor, agent, project, refs):
    return {"actor": evidence_stamp(tx, actor, project, refs),
            "agent": evidence_stamp(tx, agent, project, refs),
            "model": agent_stamp(tx, agent, project)["alias"]}


def preview(tx, actor, project):
    """Bind the displayed inventory to current grant generations, models and snapshot."""
    agents = tx.execute(
        """SELECT r.actor_id,r.grant_id,a.version,c.model_alias FROM project_role_assignments r
           JOIN actors a ON a.id=r.actor_id JOIN agent_configs c ON c.actor_id=r.actor_id
           WHERE r.org_id=%s AND r.project_id=%s AND a.enabled
             AND r.role=ANY(c.capabilities) AND 'project_read'=ANY(c.tools)
           ORDER BY r.grant_id""", (actor.org_id, project),
    ).fetchall()
    snapshot = tx.execute(
        """SELECT b.id,b.version,b.snapshot_id,b.status FROM source_bindings b
           JOIN source_readers r ON r.binding_id=b.id
           WHERE b.org_id=%s AND b.project_id=%s AND r.actor_id=%s""",
        (actor.org_id, project, actor.id),
    ).fetchone()
    return digest([project, authority(tx, actor, project), agents, snapshot])


def _require_preview(tx, write, project):
    if write.preview != preview(tx, write.actor, project):
        raise HTTPException(409, "资料或模型配置已更新，请刷新并重新确认")


def brief_row(tx, actor, brief_id):
    row = tx.execute(
        """SELECT * FROM briefs WHERE id=%s AND org_id=%s AND workflow='project' FOR UPDATE""",
        (brief_id, actor.org_id),
    ).fetchone()
    if not row:
        raise unavailable()
    project_scope(tx, actor.org_id, actor.id, row["project_id"])
    return row


def begin(tx, write: WriteRequest, query: GoalQuery):
    actor, project = write.actor, query.project_id
    lock_organization(tx, actor.org_id)
    if query.mode not in ("ask", "propose") or len(query.text) > 4000 or "\x00" in query.text or SECRET.search(query.text):
        raise HTTPException(422, "请检查问题长度并移除凭据")
    permission = "manage_members" if query.brief_id else ("share" if query.mode == "propose" else "view")
    current = project_scope(tx, actor.org_id, actor.id, project, permission)
    if not current["tool_call_limit"]:
        raise HTTPException(409, "本项目已暂停工具调用，请联系项目负责人")
    agent = Actor(query.coordinator_id, actor.org_id, "org_agent", None)
    refs = _selected(tx, actor, query)
    stamp = _stamp(tx, actor, agent, project, refs)
    _require_preview(tx, write, project)
    command = Command.prepare(actor, write.command_id, "goal." + query.mode, [write.expected_version, query])
    previous = command.receipt(tx)
    if previous:
        prior = tx.execute("SELECT * FROM goal_requests WHERE id=%s", (previous["result_id"],)).fetchone()
        if not prior or prior["authority"] != stamp or prior["status"] != "completed":
            raise HTTPException(409, "请求尚未完成或已失效，请查看目标记录")
        return prior, agent, refs, True
    brief_id = query.brief_id
    if brief_id:
        brief = brief_row(tx, actor, brief_id)
        if brief["project_id"] != project or query.mode != "propose":
            raise unavailable()
        proposal(tx, actor, brief)
        version = brief["version"]
    else:
        version = current["version"]
    expect_version(version, write.expected_version)
    if not brief_id and query.mode == "propose":
        brief_id = tx.execute(
            """INSERT INTO briefs(org_id,project_id,author_id,title,workflow)
               VALUES (%s,%s,%s,'分析中','project') RETURNING id""", (actor.org_id, project, actor.id),
        ).fetchone()["id"]
        tx.execute("INSERT INTO goal_usage(brief_id) VALUES (%s)", (brief_id,))
        version = 1
    request_id = uuid4()
    command.record(tx, request_id, version, stamp)
    row = tx.execute(
        """INSERT INTO goal_requests(id,org_id,project_id,actor_id,agent_id,command_id,brief_id,
                                    mode,version,authority,source_ids)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (request_id, actor.org_id, project, actor.id, agent.id, write.command_id, brief_id,
         query.mode, version, Jsonb(stamp), [r.id for r in refs]),
    ).fetchone()
    return row, agent, refs, False


def recheck(tx, row, actor, agent, refs):
    lock_organization(tx, actor.org_id)
    if not project_scope(tx, actor.org_id, actor.id, row["project_id"])["tool_call_limit"]:
        raise HTTPException(409, "项目额度已变更，请重新核对")
    if row["brief_id"]:
        expect_version(brief_row(tx, actor, row["brief_id"])["version"], row["version"])
    if _stamp(tx, actor, agent, row["project_id"], refs) != row["authority"]:
        raise HTTPException(409, "项目资料或授权已发生变化，请重新分析")
    if not tx.execute(
        """SELECT 1 FROM goal_requests WHERE id=%s AND status='pending'
           AND started_at + interval '10 minutes' > clock_timestamp()""", (row["id"],),
    ).fetchone():
        raise HTTPException(409, "此请求已结束或超时")


def save_proposal(tx, row, query, result, log_id):
    ids = list(row["source_ids"])
    if query.text:
        ref = record_source(tx, row["org_id"], row["project_id"], "instruction", str(row["id"]), "1", query.text)
        ids.insert(0, ref.id)
    draft = tx.execute(
        """INSERT INTO baseline_drafts(org_id,project_id,brief_id,revision,call_id,source_ids,goal,checks)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (row["org_id"], row["project_id"], row["brief_id"], row["version"]+1, log_id, ids,
         result.goal, result.checks),
    ).fetchone()["id"]
    tx.execute("INSERT INTO goal_proposals(draft_id,request_id,result) VALUES (%s,%s,%s)",
               (draft, row["id"], Jsonb(result.model_dump(mode="json"))))
    tx.execute("UPDATE briefs SET title=%s,version=version+1 WHERE id=%s", (result.goal[:120], row["brief_id"]))


def visible_proposal(tx, viewer, brief):
    """A stale pending revision must not hide the independently authorized current plan."""
    try:
        return proposal(tx, viewer, brief)
    except HTTPException:
        current = tx.execute(
            "SELECT draft_id FROM baselines WHERE brief_id=%s AND version=%s AND org_id=%s",
            (brief["id"], brief["baseline_version"], viewer.org_id),
        ).fetchone()
        if not current:
            raise
        return proposal(tx, viewer, brief, current["draft_id"], confirmed_view=True)


def proposal(tx, viewer, brief, draft_id=None, *, confirmed_view=False):
    row = tx.execute(
        """SELECT d.*,p.result,q.authority,q.agent_id,q.actor_id FROM baseline_drafts d
           JOIN goal_proposals p ON p.draft_id=d.id JOIN goal_requests q ON q.id=p.request_id
           WHERE d.brief_id=%s AND d.org_id=%s AND (%s::uuid IS NULL OR d.id=%s)
           ORDER BY d.revision DESC LIMIT 1""",
        (brief["id"], viewer.org_id, draft_id, draft_id),
    ).fetchone()
    if not row:
        raise unavailable()
    project = brief["project_id"]
    refs = resolve_refs(tx, viewer, project, tuple(row["source_ids"]))
    agent = Actor(row["agent_id"], viewer.org_id, "org_agent", None)
    author = Actor(row["actor_id"], viewer.org_id, "human", None)
    # A draft still requires the original author and coordinator. A confirmed
    # baseline has its own authority; the owner can recover a stopped plan.
    accepted = tx.execute(
        "SELECT id FROM baselines WHERE brief_id=%s AND version=%s AND draft_id=%s",
        (brief["id"], brief["baseline_version"], row["id"]),
    ).fetchone()
    if accepted and (confirmed_view or draft_id is None):
        load_goal(tx, viewer, accepted["id"], strict_agents=False)
    elif _stamp(tx, author, agent, project, refs) != row["authority"]:
        raise unavailable()
    return row, refs


def confirm(tx: Tx, write: WriteRequest, brief_id: UUID, draft_id: UUID, scope: GoalScope) -> GoalContext:
    actor = write.actor
    lock_organization(tx, actor.org_id)
    brief = brief_row(tx, actor, brief_id)
    project = brief["project_id"]
    project_scope(tx, actor.org_id, actor.id, project, "manage_members")
    _require_preview(tx, write, project)
    command = Command.prepare(actor, write.command_id, "goal.confirm",
                              [brief_id, draft_id, write.expected_version, scope])
    if saved := command.replay(tx):
        return load_goal(tx, actor, saved)
    expect_version(brief["version"], write.expected_version)
    draft, refs = proposal(tx, actor, brief, draft_id)
    expect_version(draft["revision"], write.expected_version)
    if draft["result"]["questions"]:
        raise HTTPException(409, "请先在目标中补充待澄清的内容，再重新分析")
    if (not 1 <= scope.model_limit <= 48 or draft["agent_id"] not in scope.agents
            or len(scope.agents) != len(set(scope.agents))):
        raise HTTPException(422, "请保留负责本次分析的协调智能体，并核对额度")
    if tx.execute("SELECT 1 FROM goal_requests WHERE brief_id=%s AND status='pending' AND "
                  "started_at + interval '10 minutes' > clock_timestamp()", (brief_id,)).fetchone():
        raise HTTPException(409, "仍有新的目标分析正在进行")
    if not tx.execute(
        """UPDATE goal_usage SET model_limit=%s WHERE brief_id=%s AND used+reserved<=%s RETURNING used""",
        (scope.model_limit, brief_id, scope.model_limit),
    ).fetchone():
        raise HTTPException(409, "额度不能低于已使用和已预留的调用数")
    agents = {}
    for key in scope.agents:
        member = Actor(key, actor.org_id, "org_agent", None)
        agents[str(key)] = evidence_stamp(tx, member, project, refs)
    policy = {"agents": agents, "tools": ["project_read"], "destination": "analysis",
              "confirmed_by": evidence_stamp(tx, actor, project, refs), "workflow": "project",
              "refs": [str(ref.id) for ref in refs], "model_limit": scope.model_limit,
              "coordinator": str(draft["agent_id"]), "writable_paths": []}
    if any(ref.kind in ("file", "issue") for ref in refs):
        policy["base_sha"] = tx.execute(
            "SELECT commit_sha FROM source_snapshots WHERE id=%s", (policy["confirmed_by"]["snapshot"],),
        ).fetchone()["commit_sha"]
    version = brief["baseline_version"] + 1
    key = tx.execute(
        """INSERT INTO baselines(org_id,project_id,brief_id,version,draft_id,confirmed_by,source_ids,goal,checks)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (actor.org_id, project, brief_id, version, draft_id, actor.id,
         draft["source_ids"], draft["goal"], draft["checks"]),
    ).fetchone()["id"]
    tx.execute(
        """INSERT INTO goal_scopes(baseline_id,brief_id,project_id,org_id,policy,scope_digest,model_limit)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (key, brief_id, project, actor.org_id, Jsonb(policy), digest(policy), scope.model_limit),
    )
    tx.execute(
        """INSERT INTO goal_sources(baseline_id,project_id,org_id,position,evidence_id)
           SELECT %s,%s,%s,n,id FROM unnest(%s::uuid[]) WITH ORDINALITY AS src(id,n)""",
        (key, project, actor.org_id, draft["source_ids"]),
    )
    if version > 1:
        from .dispatch import close_baseline
        previous = tx.execute("SELECT id FROM baselines WHERE brief_id=%s AND version=%s",
                              (brief_id, version-1)).fetchone()
        close_baseline(tx, previous["id"])
    tx.execute("UPDATE briefs SET baseline_version=%s,version=version+1 WHERE id=%s", (version, brief_id))
    tx.execute("INSERT INTO brief_events(brief_id,actor_id,baseline_id,event) VALUES (%s,%s,%s,%s)",
               (brief_id, actor.id, key, "superseded" if version > 1 else "confirmed"))
    command.record(tx, key, version, {"scope": digest(policy)})
    return load_goal(tx, actor, key)
