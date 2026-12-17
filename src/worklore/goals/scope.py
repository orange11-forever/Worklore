"""Resolve an entire set of evidence references or disclose none of it."""
import json
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.policy import PolicyDenied, project_scope
from worklore.identity.session import lock_organization

from .contracts import EvidenceRef, GoalContext


def digest(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), default=str).encode()).hexdigest()


def unavailable():
    return PolicyDenied("goal_unavailable", missing=True)


def authority(tx: Tx, actor: Actor, project_id: UUID) -> dict:
    """Return live identities. A revoked and re-granted role has a different grant_id."""
    if actor.kind == "human":
        scope = project_scope(tx, actor.org_id, actor.id, project_id)
        if scope["frozen"]:
            raise unavailable()
    elif actor.kind != "org_agent":
        raise unavailable()
    grants = tx.execute(
        """SELECT m.membership_id,r.grant_id,r.role,a.version
           FROM project_members m JOIN project_role_assignments r USING (org_id,project_id,actor_id)
           JOIN actors a ON a.id=m.actor_id AND a.org_id=m.org_id
           JOIN projects p ON p.id=m.project_id AND p.org_id=m.org_id
           LEFT JOIN agent_configs c ON c.actor_id=a.id AND c.org_id=a.org_id
           WHERE m.org_id=%s AND m.project_id=%s AND m.actor_id=%s AND a.kind=%s AND a.enabled
             AND NOT p.frozen AND (a.kind='human' OR
                 (r.role=ANY(c.capabilities) AND 'project_read'=ANY(c.tools)))
           ORDER BY r.role""", (actor.org_id, project_id, actor.id, actor.kind),
    ).fetchall()
    if not grants:
        raise unavailable()
    return {"membership": str(grants[0]["membership_id"]),
            "grants": {g["role"]: str(g["grant_id"]) for g in grants},
            "version": grants[0]["version"]}


def _ref(row):
    return EvidenceRef(**{key: row[key] for key in EvidenceRef.__annotations__})


def record_source(tx, org_id, project_id, kind, resource, revision, body) -> EvidenceRef:
    """Private service API. Only trusted input adapters may construct evidence."""
    key = (org_id, project_id, kind, resource, revision, digest(body))
    row = tx.execute(
        """INSERT INTO evidence_versions (org_id,project_id,kind,resource,revision,digest,body)
           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""", (*key, body),
    ).fetchone()
    if not row:
        row = tx.execute(
            """SELECT * FROM evidence_versions WHERE (org_id,project_id,kind,resource,revision,digest)
               =(%s,%s,%s,%s,%s,%s)""", key,
        ).fetchone()
    return _ref(row)


def resolve_refs(tx: Tx, actor: Actor, project_id: UUID, ids: tuple[UUID, ...]) -> tuple[EvidenceRef, ...]:
    if not ids or len(ids) != len(set(ids)) or len(ids) > 501:
        raise HTTPException(422, "请选择不同的项目资料")
    authority(tx, actor, project_id)
    rows = tx.execute(
        """SELECT * FROM evidence_versions WHERE org_id=%s AND project_id=%s AND id=ANY(%s)""",
        (actor.org_id, project_id, list(ids)),
    ).fetchall()
    if len(rows) != len(ids):
        raise unavailable()
    sources = [r["id"] for r in rows if r["kind"] in ("file", "issue")]
    if sources:
        from worklore.sources.sync import check_entries
        check_entries(tx, actor, project_id, sources)
    index = {}
    for row in rows:
        ref = _ref(row)
        if digest(row["body"]) != ref.digest:
            raise unavailable()
        if ref.kind == "share":
            share = tx.execute(
                """SELECT fields,source_version FROM project_shares WHERE org_id=%s AND project_id=%s AND id=%s""",
                (actor.org_id, project_id, UUID(ref.resource)),
            ).fetchone()
            if not share or str(share["source_version"]) != ref.revision:
                raise unavailable()
        elif ref.kind not in ("instruction", "issue", "file"):
            raise unavailable()
        index[ref.id] = ref
    return tuple(index[key] for key in ids)


def load_goal(tx: Tx, actor: Actor, baseline_id: UUID, *, strict_agents: bool = True) -> GoalContext:
    lock_organization(tx, actor.org_id)
    row = tx.execute(
        """SELECT v.*,s.policy,s.scope_digest,s.model_limit FROM baselines v
           JOIN briefs b ON b.id=v.brief_id AND b.baseline_version=v.version
           JOIN goal_scopes s ON s.baseline_id=v.id
           WHERE v.id=%s AND v.org_id=%s AND b.workflow='project' FOR SHARE OF b""",
        (baseline_id, actor.org_id),
    ).fetchone()
    if not row:
        raise unavailable()
    refs = tuple(r["evidence_id"] for r in tx.execute(
        "SELECT evidence_id FROM goal_sources WHERE baseline_id=%s ORDER BY position", (baseline_id,)))
    if list(refs) != row["source_ids"] or digest(row["policy"]) != row["scope_digest"]:
        raise unavailable()
    project = row["project_id"]
    agents = tuple(UUID(key) for key in row["policy"]["agents"])
    if actor.kind != "human" and actor.id not in agents:
        raise unavailable()
    from .service import evidence_stamp
    resolved = resolve_refs(tx, actor, project, refs)
    if row["policy"]["refs"] != list(map(str, refs)):
        raise unavailable()
    confirmer = Actor(row["confirmed_by"], actor.org_id, "human", None)
    if evidence_stamp(tx, confirmer, project, resolved) != row["policy"]["confirmed_by"]:
        raise unavailable()
    active = []
    for agent_id in agents:
        agent = Actor(agent_id, actor.org_id, "org_agent", None)
        try:
            if evidence_stamp(tx, agent, project, resolved) != row["policy"]["agents"][str(agent_id)]:
                raise unavailable()
        except HTTPException:
            if strict_agents or agent_id == actor.id:
                raise
        else:
            active.append(agent_id)
    return GoalContext(row["brief_id"], baseline_id, row["version"], actor.org_id, project,
                       row["goal"], tuple(row["checks"]), resolved,
                       tuple(active), row["scope_digest"], row["model_limit"])
