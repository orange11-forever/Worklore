import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.db import Tx
from worklore.goals.contracts import WriteRequest
from worklore.goals.scope import authority, digest, unavailable
from worklore.identity.accounts import Actor
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import active_human, project_scope
from worklore.identity.session import lock_organization


@dataclass(frozen=True)
class Binding:
    org_id: UUID
    project_id: UUID
    alias: str
    ref: str
    paths: tuple[str, ...]
    local: Path | None = field(repr=False)
    github: str | None
    development: dict | None = None

    @property
    def fingerprint(self):
        values=asdict(self)
        if self.development is None:
            values.pop("development")
        return digest(values)


def valid_path(path):
    return (isinstance(path, str) and path.isprintable() and len(path) <= 512
            and not any(c in path for c in "\\:")
            and all(part not in ("", ".", "..") for part in path.split("/")))


def configuration(org_id, project_id, alias):
    try:
        raw = json.loads(Path(os.environ["WORKLORE_SOURCE_CATALOG"]).read_text(encoding="utf-8-sig"))[alias]
        if (not re.fullmatch(r"[\w.-]{1,64}", alias) or raw["org_id"] != str(org_id)
                or raw["project_id"] != str(project_id)):
            raise ValueError
        branch = raw["ref"]
        paths = raw["paths"]
        if (not re.fullmatch(r"[a-zA-Z0-9][\w./-]{0,119}", branch, re.ASCII) or ".." in branch
                or not valid_path(branch) or not isinstance(paths, list) or not 1 <= len(paths) <= 100
                or not all(p == "." or valid_path(p) for p in paths)):
            raise ValueError
        local = Path(raw["local"]) if raw.get("local") else None
        repo = raw.get("github")
        if not local and not repo:
            raise ValueError
        if local and (not local.is_absolute() or not local.is_dir()):
            raise ValueError
        if repo is not None and (not re.fullmatch(r"[\w-]+/[\w-][\w.-]*", repo, re.ASCII)
                                 or ".." in repo or repo.endswith((".git", "."))):
            raise ValueError
        settings=raw.get("development")
        if settings is not None:
            from worklore.development.execution import Policy
            Policy.model_validate(settings,strict=True)
        return Binding(org_id, project_id, alias, branch, tuple(sorted(set(paths))),
                       local.resolve() if local else None, repo,settings)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, RuntimeError):
        raise ValueError("请核对来源目录、组织、项目、分支和允许的路径") from None


def check_repository(tx: Tx, project_id: UUID, repository: str, *, registering=False):
    """Lock both namespaces before assigning a remote to either workflow."""
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (str(project_id),))
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(lower(%s),2))", (repository,))
    conflicts = tx.execute(
        """SELECT project_id,repository,false AS source FROM repository_bindings
           WHERE project_id=%s OR lower(repository)=lower(%s)
           UNION ALL SELECT project_id,repository,true FROM source_bindings
           WHERE project_id=%s OR lower(repository)=lower(%s)""",
        (project_id, repository, project_id, repository),
    )
    for row in conflicts:
        if row["project_id"] != project_id or (
            not (registering and row["source"]) and (row["repository"] or "").lower() != repository.lower()
        ):
            raise ValueError("仓库与项目的现有绑定不一致")


def register(tx: Tx, org_id: UUID, project_id: UUID, alias: str) -> UUID:
    spec = configuration(org_id, project_id, alias)
    lock_organization(tx, org_id)
    if not tx.execute("SELECT 1 FROM projects WHERE id=%s AND org_id=%s", (project_id, org_id)).fetchone():
        raise ValueError("来源项目不可用")
    if spec.github:
        check_repository(tx, project_id, spec.github, registering=True)
    elif tx.execute("SELECT 1 FROM repository_bindings WHERE project_id=%s", (project_id,)).fetchone():
        raise ValueError("此项目已有交付仓库，请同时登记对应的 GitHub 身份")
    row = tx.execute("SELECT * FROM source_bindings WHERE project_id=%s FOR UPDATE", (project_id,)).fetchone()
    if row and row["config_digest"] == spec.fingerprint:
        return row["id"]
    origins = [k for k in ("local", "github") if getattr(spec, k)]
    if row:
        tx.execute("DELETE FROM source_readers WHERE binding_id=%s", (row["id"],))
    return tx.execute(
        """INSERT INTO source_bindings AS b(org_id,project_id,alias,config_digest,repository,origins,branch,paths)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (project_id) DO UPDATE SET alias=excluded.alias, config_digest=excluded.config_digest,
             repository=excluded.repository,origins=excluded.origins,branch=excluded.branch,paths=excluded.paths,
             state='pending',status='empty',version=b.version+1,snapshot_id=NULL,synced_at=NULL RETURNING id""",
        (org_id, project_id, alias, spec.fingerprint, spec.github, origins, spec.ref, list(spec.paths)),
    ).fetchone()["id"]


def require_manager(tx, actor):
    member = active_human(tx, actor.org_id, actor.id)
    if actor.kind != "human" or member["role"] not in ("owner", "admin"):
        raise HTTPException(403, "仅组织管理人员可批准来源")
    return {"membership": str(member["membership_id"]), "version": member["version"], "role": member["role"]}


def _change(tx, write, key, action, readers=()):
    actor = write.actor
    lock_organization(tx, actor.org_id)
    row = tx.execute("SELECT * FROM source_bindings WHERE id=%s AND org_id=%s FOR UPDATE",
                     (key, actor.org_id)).fetchone()
    if not row:
        raise unavailable()
    project = row["project_id"]
    if action in ("approve", "revoke"):
        operator = require_manager(tx, actor)
    else:
        project_scope(tx, actor.org_id, actor.id, project, "manage_agents")
        operator = authority(tx, actor, project)
    actors = tx.execute("SELECT * FROM actors WHERE org_id=%s AND id=ANY(%s)", (actor.org_id, list(readers)))
    selected = {r["id"]: Actor(r["id"], actor.org_id, r["kind"], r["owner_id"]) for r in actors}
    if len(selected) != len(readers):
        raise unavailable()
    stamps = {str(a.id): authority(tx, a, project) for a in selected.values()}
    proof = {"config": row["config_digest"], "readers": stamps, "operator": operator}
    command = Command.prepare(actor, write.command_id, "source." + action, [key, write.expected_version, readers])
    receipt = command.receipt(tx)
    if receipt:
        expect_version(row["version"], receipt["result_version"])
        if receipt["authority"] != proof:
            raise unavailable()
        return row["version"]
    expect_version(row["version"], write.expected_version)
    if (action == "approve") != (row["state"] == "pending"):
        raise HTTPException(409, "请先由组织确认最新来源")
    if action == "enable" and (not readers or len(readers) != len(set(readers))):
        raise HTTPException(422, "请勾选至少一名有效读者")
    tx.execute("DELETE FROM source_readers WHERE binding_id=%s", (key,))
    for reader_id in readers:
        tx.execute("""INSERT INTO source_readers(binding_id,org_id,project_id,actor_id,identity)
                      VALUES (%s,%s,%s,%s,%s)""", (key, actor.org_id, project, reader_id, Jsonb(stamps[str(reader_id)])))
    state = {"approve": "approved", "enable": "enabled", "disable": "approved", "revoke": "pending"}[action]
    updated = tx.execute(
        """UPDATE source_bindings SET state=%s,version=version+1,status='empty',snapshot_id=NULL,synced_at=NULL
           WHERE id=%s RETURNING version""", (state, key)).fetchone()["version"]
    command.record(tx, key, updated, proof)
    return updated


def approve(tx: Tx, write: WriteRequest, binding_id: UUID) -> int:
    return _change(tx, write, binding_id, "approve")


def revoke(tx: Tx, write: WriteRequest, binding_id: UUID) -> int:
    return _change(tx, write, binding_id, "revoke")


def enable(tx: Tx, write: WriteRequest, binding_id: UUID, readers: tuple[UUID, ...]) -> int:
    return _change(tx, write, binding_id, "enable", readers)


def disable(tx: Tx, write: WriteRequest, binding_id: UUID) -> int:
    return _change(tx, write, binding_id, "disable")
