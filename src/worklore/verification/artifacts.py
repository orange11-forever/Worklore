"""Versioned authored files, coverage decisions and reproducible candidate trees."""
import json
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.agents.developer import Patch
from worklore.db import Tx
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import lock_organization
from worklore.projects.access import require_capability
from worklore.tasks.graph import current_baseline
from worklore.verification import repository
from worklore.verification.runner import (
    CHECK_COMMAND,
    TEST_PATH,
    Snapshot,
    Suite,
    driver_digest,
)
from worklore.verification.wl128 import PROBES, VERSION


def digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def file_digest(item):
    return digest([item["kind"], item["source"], item["mapping"], item["version"], item["base_sha"]])


def store_file(tx, task, call_id, base_sha, authored: Patch | Suite):
    version = tx.execute("SELECT count(*)+1 v FROM artifacts WHERE task_id=%s", (task["id"],)).fetchone()["v"]
    mapping = {k: {"test": name, "check": authored.bindings[k]}
               for k,name in authored.mapping.items()} if isinstance(authored, Suite) else {}
    item = {"version": version, "kind": task["kind"], "source": authored.source, "mapping": mapping,
            "base_sha": base_sha}
    return tx.execute(
        """INSERT INTO artifacts (org_id,project_id,baseline_id,task_id,author_id,call_id,version,kind,
                  base_sha,source,mapping,digest)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (task["org_id"], task["project_id"], task["baseline_id"], task["id"], task["executor_id"], call_id,
         version, task["kind"], base_sha, authored.source, Jsonb(mapping), file_digest(item)),
    ).fetchone()["id"]


def role_key(tx, org_id, project_id, actor_id, role):
    row = tx.execute(
        """SELECT r.grant_id,m.membership_id,h.version FROM project_role_assignments r
           JOIN project_members m USING(actor_id,org_id,project_id)
           JOIN org_memberships h USING(actor_id,org_id)
           JOIN accounts c ON c.id=h.account_id JOIN actors a ON a.id=h.actor_id
           WHERE r.org_id=%s AND r.project_id=%s AND r.actor_id=%s AND r.role=%s
             AND h.status='active' AND c.enabled AND a.enabled""",
        (org_id, project_id, actor_id, role),
    ).fetchone()
    return digest(row) if row else None


def coverage_data(tx, suite_id, org_id=None):
    row = tx.execute(
        """SELECT a.*,t.state,t.output_id,w.coverage_owner,w.coverage_version,b.title,
                  v.checks,v.version AS baseline_version,h.display_name
           FROM artifacts a JOIN tasks t ON t.id=a.task_id
           JOIN workflow_assignments w ON w.baseline_id=a.baseline_id
           JOIN baselines v ON v.id=a.baseline_id JOIN briefs b ON b.id=v.brief_id
           JOIN actors h ON h.id=w.coverage_owner
           WHERE a.id=%s AND a.kind='prepare_checks' AND v.version=b.baseline_version
           AND a.org_id=coalesce(%s,a.org_id)""", (suite_id, org_id),
    ).fetchone()
    if not row or row["output_id"] != suite_id or row["state"] != "done":
        return None
    key = role_key(tx, row["org_id"], row["project_id"], row["coverage_owner"], "owner")
    row["fingerprint"] = digest([row["id"], file_digest(row), row["coverage_owner"], row["coverage_version"],
                                 key, row["checks"], VERSION, PROBES, CHECK_COMMAND, driver_digest()]) if key else None
    return row


def coverage_valid(tx, suite_id):
    suite = coverage_data(tx, suite_id)
    return bool(suite and suite["fingerprint"] and suite["digest"] == file_digest(suite) and tx.execute(
        "SELECT 1 FROM coverage_confirmations WHERE suite_id=%s AND actor_id=%s AND fingerprint=%s",
        (suite_id, suite["coverage_owner"], suite["fingerprint"]),
    ).fetchone())


def confirm_coverage(tx, actor, suite_id, expected_version, command_id, fingerprint):
    lock_organization(tx, actor.org_id)
    suite = coverage_data(tx, suite_id, actor.org_id)
    if not suite:
        raise HTTPException(404, "用例不可用")
    require_capability(tx, actor, suite["project_id"], "manage_members")
    if actor.id != suite["coverage_owner"]:
        raise HTTPException(403, "仅指定的覆盖确认人可以操作")
    expect_version(suite["coverage_version"], expected_version)
    if (not fingerprint or fingerprint != suite["fingerprint"] or suite["digest"] != file_digest(suite)
            or suite["mapping"].keys() != PROBES.keys()):
        raise HTTPException(409, "用例或授权已改变，请重新核对")
    cmd = Command.prepare(actor, command_id, "coverage.confirm", [suite_id, expected_version, fingerprint])
    if not cmd.replay(tx):
        previous = coverage_valid(tx, suite_id)
        tx.execute(
            """INSERT INTO coverage_confirmations (suite_id,actor_id,fingerprint)
               VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", (suite_id, actor.id, fingerprint),
        )
        cmd.record(tx, suite_id, expected_version, {"fingerprint": fingerprint})
        if not previous:
            # A new approval of coverage is needed when the check contract
            # changes. Never reuse a passing run made under the old rules.
            tx.execute(
                """UPDATE tasks SET state='waiting',version=version+1,output_id=NULL,reason='覆盖确认已更新'
                   WHERE baseline_id=%s AND ((kind='verify' AND state='done')
                     OR (kind='deliver' AND state='approved'))""", (suite["baseline_id"],),
            )
        advance(tx, suite["baseline_id"], actor.id)
    return suite


def _pair(tx, base_id):
    return {r["kind"]: r for r in tx.execute(
        """SELECT a.* FROM tasks t JOIN artifacts a ON a.id=t.output_id AND a.task_id=t.id
           WHERE t.baseline_id=%s AND t.state='done' AND a.baseline_id=t.baseline_id
             AND a.kind=t.kind AND a.author_id=t.executor_id""", (base_id,),
    )}


def assemble(tx: Tx, patch_id: UUID, suite_id: UUID, base_sha: str) -> Snapshot:
    row = tx.execute("SELECT * FROM artifacts WHERE id=%s AND kind='implement'", (patch_id,)).fetchone()
    if not row:
        raise HTTPException(409, "实现版本不存在")
    lock_organization(tx, row["org_id"])
    current_baseline(tx, row["baseline_id"])
    project = row["project_id"]
    inputs = _pair(tx, row["baseline_id"])
    suite = inputs.get("prepare_checks")
    if (not suite or inputs.get("implement") != row or suite["id"] != suite_id
            or row["author_id"] == suite["author_id"] or not coverage_valid(tx, suite_id)
            or any(f["base_sha"] != base_sha or f["digest"] != file_digest(f) for f in inputs.values())
            or repository.ensure_repository(tx, project)["base_sha"] != base_sha):
        raise HTTPException(409, "实现、覆盖确认或基准已变更")
    previous = tx.execute("SELECT * FROM snapshots WHERE patch_id=%s AND suite_id=%s", (patch_id, suite_id)).fetchone()
    files = repository.read_tree(project, base_sha)
    files.update({"filter.mjs": row["source"], TEST_PATH: suite["source"]})
    if previous:
        snapshot = Snapshot(base_sha, previous["commit_sha"], files, previous["id"])
        if (snapshot.digests != previous["file_digests"] or previous["base_sha"] != base_sha
                or repository.read_tree(project, snapshot.commit_sha, candidate=True) != files):
            raise HTTPException(409, "候选快照不匹配")
        return snapshot
    snap = Snapshot(base_sha, repository.commit(project, files, base_sha), files, uuid4())
    tx.execute(
        """INSERT INTO snapshots (id,baseline_id,patch_id,suite_id,base_sha,commit_sha,file_digests)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (snap.id, row["baseline_id"], patch_id, suite_id, base_sha, snap.commit_sha, Jsonb(snap.digests)),
    )
    return snap


def advance(tx, baseline_id, sender):
    from worklore.tasks.handoff import offer
    pair = _pair(tx, baseline_id)
    if len(pair) != 2 or not coverage_valid(tx, pair["prepare_checks"]["id"]):
        return
    task = tx.execute("SELECT * FROM tasks WHERE baseline_id=%s AND kind='verify' FOR UPDATE",
                      (baseline_id,)).fetchone()
    if task["state"] != "waiting":
        return
    patch, suite = pair["implement"], pair["prepare_checks"]
    assemble(tx, patch["id"], suite["id"], patch["base_sha"])
    tx.execute("UPDATE tasks SET state='ready',version=version+1,reason=NULL WHERE id=%s", (task["id"],))
    offer(tx, task["id"], task["executor_id"], [baseline_id, patch["id"], suite["id"]], sender_id=sender)


def verify_inputs(tx, task, executor_id):
    if task["kind"] != "verify" or executor_id != task["executor_id"]:
        raise HTTPException(403, "仅指定测试智能体可以验证")
    pair = _pair(tx, task["baseline_id"])
    if len(pair) != 2:
        raise HTTPException(409, "等待实现和用例")
    patch, suite = pair["implement"], pair["prepare_checks"]
    if executor_id == patch["author_id"]:
        raise HTTPException(403, "实现者不能验证自己的代码")
    snap = assemble(tx, patch["id"], suite["id"], patch["base_sha"])
    return snap, Suite(suite["source"], {k:v["test"] for k,v in suite["mapping"].items()},
                       suite["version"], suite["id"], {k:v["check"] for k,v in suite["mapping"].items()})
