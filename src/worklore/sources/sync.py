"""Publish a complete authorized snapshot atomically after collection outside the transaction."""
from uuid import UUID

from fastapi import HTTPException

from worklore.goals.contracts import EvidenceRef
from worklore.goals.scope import (
    authority,
    digest,
    record_source,
    resolve_refs,
    unavailable,
)
from worklore.identity.session import lock_organization

from . import github, local
from .catalog import configuration


def _binding(tx, key):
    org = tx.execute("SELECT org_id FROM source_bindings WHERE id=%s", (key,)).fetchone()
    if not org:
        raise unavailable()
    lock_organization(tx, org["org_id"])
    row = tx.execute(
        """SELECT b.* FROM source_bindings b JOIN projects p ON p.id=b.project_id
           WHERE b.id=%s AND b.state='enabled' AND NOT p.frozen FOR UPDATE OF b""", (key,),
    ).fetchone()
    if not row:
        raise ValueError("请先确认组织批准和项目读者")
    return row


def _store(tx, row, origin, snap):
    org, project = row["org_id"], row["project_id"]
    hashed = digest((origin, snap.commit_sha, snap.entries, snap.omitted))
    old = tx.execute(
        """SELECT id FROM source_snapshots WHERE binding_id=%s AND binding_version=%s AND digest=%s""",
        (row["id"], row["version"], hashed),
    ).fetchone()
    if old:
        key = old["id"]
    else:
        key = tx.execute(
            """INSERT INTO source_snapshots(binding_id,project_id,org_id,binding_version,origin,commit_sha,digest,omitted)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (row["id"], project, org, row["version"], origin, snap.commit_sha, hashed, list(snap.omitted)),
        ).fetchone()["id"]
        for entry in snap.entries:
            ref = record_source(tx, org, project, entry.kind, entry.name, entry.revision, entry.body)
            tx.execute("INSERT INTO source_entries(snapshot_id,project_id,org_id,evidence_id) VALUES (%s,%s,%s,%s)",
                       (key, project, org, ref.id))
    tx.execute(
        """UPDATE source_bindings SET snapshot_id=%s,status=%s,synced_at=clock_timestamp() WHERE id=%s""",
        (key, "partial" if snap.omitted else "ready", row["id"]),
    )
    return key


def refresh(binding_id: UUID, *, origin: str, issue: int | None, transaction) -> UUID:
    with transaction() as tx:
        start = _binding(tx, binding_id)
    if origin not in start["origins"] or (issue is not None and origin != "github"):
        raise ValueError("请选择已登记的入口，只有 GitHub 接受 Issue 编号")
    config_ok = False
    try:
        config = configuration(start["org_id"], start["project_id"], start["alias"])
        if config.fingerprint != start["config_digest"]:
            raise ValueError("来源配置已变化，请重新登记并批准")
        config_ok = True
        if origin == "local":
            sha = local.head(config)
            snap = local.collect(config, sha)
            moved = sha != local.head(config)
        else:
            sha, tree = github.head(config)
            snap = github.collect(config, sha, issue, tree_sha=tree)
            moved = (sha, tree) != github.head(config)
        if moved:
            raise ValueError("读取期间分支已移动，请重新同步")
        with transaction() as tx:
            row = _binding(tx, binding_id)
            config_ok = False
            config_ok = configuration(row["org_id"], row["project_id"], row["alias"]) == config
            if row["version"] != start["version"] or row["synced_at"] != start["synced_at"] or not config_ok:
                raise ValueError("来源或授权已改变，请重新同步")
            return _store(tx, row, origin, snap)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException) as exc:
        with transaction() as tx:
            lock_organization(tx, start["org_id"])
            if not config_ok:
                changed = tx.execute(
                    """UPDATE source_bindings SET state='pending',status='stale',snapshot_id=NULL,
                              synced_at=NULL,version=version+1
                       WHERE id=%s AND version=%s AND synced_at IS NOT DISTINCT FROM %s RETURNING id""",
                    (binding_id, start["version"], start["synced_at"]),
                ).fetchone()
                if changed:
                    tx.execute("DELETE FROM source_readers WHERE binding_id=%s", (binding_id,))
            else:
                tx.execute(
                    """UPDATE source_bindings SET status='stale',
                              snapshot_id=CASE WHEN %s THEN NULL ELSE snapshot_id END
                       WHERE id=%s AND version=%s AND synced_at IS NOT DISTINCT FROM %s
                       AND (snapshot_id IS NULL OR snapshot_id IN (SELECT id FROM source_snapshots WHERE origin=%s))""",
                    (isinstance(exc, github.SourceDenied), binding_id, start["version"], start["synced_at"], origin),
                )
        if type(exc) is ValueError:
            raise
        raise ValueError("来源同步失败，保留上次快照") from None


def access(tx, actor, project_id):
    row = tx.execute(
        """SELECT b.snapshot_id,b.version,b.status,r.identity FROM source_bindings b
           JOIN source_readers r ON r.binding_id=b.id
           WHERE b.org_id=%s AND b.project_id=%s AND r.actor_id=%s AND b.state='enabled'""",
        (actor.org_id, project_id, actor.id),
    ).fetchone()
    if not row or row["identity"] != authority(tx, actor, project_id):
        raise unavailable()
    return row


def check_entries(tx, actor, project_id, ids):
    current = access(tx, actor, project_id)
    found = tx.execute(
        "SELECT count(*) AS n FROM source_entries WHERE snapshot_id=%s AND evidence_id=ANY(%s)",
        (current["snapshot_id"], list(ids)),
    ).fetchone()["n"]
    if found != len(ids):
        raise unavailable()
    return current


def available(tx, actor, project_id) -> tuple[EvidenceRef, ...]:
    current = access(tx, actor, project_id)
    ids = tuple(r["evidence_id"] for r in tx.execute(
        """SELECT s.evidence_id FROM source_entries s JOIN evidence_versions e ON e.id=s.evidence_id
           WHERE s.snapshot_id=%s ORDER BY e.kind DESC,e.resource""", (current["snapshot_id"],)))
    return resolve_refs(tx, actor, project_id, ids) if ids else ()


def fragments(tx, actor, ref: EvidenceRef, first: int, last: int) -> str:
    current, = resolve_refs(tx, actor, ref.project_id, (ref.id,))
    if ref != current:
        raise unavailable()
    body = tx.execute("SELECT body FROM evidence_versions WHERE id=%s", (ref.id,)).fetchone()["body"]
    lines = body.splitlines()
    if not 1 <= first <= last <= len(lines) or last - first >= 80:
        raise HTTPException(422, "引用行号超出允许范围")
    result = "\n".join(lines[first-1:last])
    if len(result.encode()) > 24576:
        raise HTTPException(422, "所选片段过长，请缩小范围")
    return result
