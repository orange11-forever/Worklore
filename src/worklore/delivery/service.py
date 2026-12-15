"""Scoped repository setup and durable intent. The web process never calls the connector."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from worklore.db import transaction as db_transaction
from worklore.delivery import approval
from worklore.delivery.port import RepositoryPort, assert_target
from worklore.identity.session import lock_organization
from worklore.sources.catalog import check_repository
from worklore.verification.repository import commit, git, read_tree
from worklore.verification.runner import sample_files

FAULTY_DIGEST = "a8fe8d349126f5d7e7becbe4f8db2ebe6a0724f7984f7b83112492254c19beaa"


@dataclass(frozen=True)
class Delivery:
    id: UUID
    decision_id: UUID
    status: str
    pr_number: int | None
    pr_url: str | None

    @classmethod
    def from_row(cls, row):
        return cls(row["id"], row["decision_id"], row["status"], row["pr_number"], row["pr_url"])


def _project(tx, org, project):
    if not tx.execute("SELECT id FROM projects WHERE id=%s AND org_id=%s AND NOT frozen", (project, org)).fetchone():
        raise ValueError("请指定此组织中可用的试点项目")


def import_base(repository: RepositoryPort, *, transaction=db_transaction, rework: Path | None = None) -> str:
    """Fetch only the selected target. An isolated fault trial cannot produce a GitHub approval."""
    org, project = repository.org_id, repository.project_id
    with transaction() as tx:
        _project(tx, org, project)
        check_repository(tx, project, repository.repository)
        previous = tx.execute("SELECT * FROM repository_bindings WHERE project_id=%s", (project,)).fetchone()
        if previous and previous["repository"] != repository.repository:
            raise ValueError("此项目已绑定其他仓库")
    git(project, "init", "--bare", "--initial-branch=main", "--template=", ".")
    if rework:
        faulty = rework.read_text(encoding="utf8")
        if sha256(faulty.encode()).hexdigest() != FAULTY_DIGEST:
            raise ValueError("仅接受 WL-128 已登记的返工样例")
        base = commit(project, sample_files() | {"filter.mjs": faulty})
        name = "rework/task-board/" + project.hex
    else:
        base = repository.fetch_base()
        read_tree(project, base)
        name = repository.repository
    with transaction() as tx:
        lock_organization(tx, org)
        _project(tx, org, project)
        check_repository(tx, project, repository.repository)
        tx.execute("""INSERT INTO repository_bindings(project_id,org_id,repository)
                      VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", (project, org, repository.repository))
        if not tx.execute("SELECT 1 FROM repository_bindings WHERE project_id=%s AND org_id=%s AND repository=%s",
                          (project, org, repository.repository)).fetchone():
            raise ValueError("该仓库与项目的绑定不一致")
        tx.execute(
            """INSERT INTO project_repositories AS p(project_id,repository,base_sha,work_branch,target_branch)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT (project_id) DO UPDATE
               SET repository=excluded.repository,base_sha=excluded.base_sha,work_branch=excluded.work_branch,
                   target_branch=excluded.target_branch,version=p.version+1
               WHERE (p.repository,p.base_sha,p.work_branch,p.target_branch)
                 IS DISTINCT FROM (excluded.repository,excluded.base_sha,excluded.work_branch,excluded.target_branch)""",
            (project, name, base, repository.work_branch, repository.target_branch),
        )
        git(project, "update-ref", "refs/heads/main", base)
    return base


def authorized_scope(tx, decision_id: UUID) -> approval.ApprovalScope:
    return approval.check_approval(tx, decision_id)


def deliver(decision_id: UUID, *, transaction=db_transaction, repository=None) -> Delivery:
    from worklore.delivery.reconcile import reconcile

    with transaction() as tx:
        prior = tx.execute("SELECT id FROM deliveries WHERE decision_id=%s", (decision_id,)).fetchone()
        if not prior:
            scope = authorized_scope(tx, decision_id)
            if repository is None:
                from worklore.delivery.github import GitHub
                repository = GitHub.from_env(scope.org_id, scope.project_id)
            assert_target(repository, scope)
            if not repository.simulated and not tx.execute(
                "SELECT 1 FROM repository_bindings WHERE project_id=%s AND org_id=%s AND repository=%s",
                (scope.project_id, scope.org_id, scope.repository),
            ).fetchone():
                raise ValueError("请先从已指定的测试仓库导入基准")
            tx.execute(
                """INSERT INTO deliveries(org_id,project_id,task_id,review_id,decision_id,repository,
                       work_branch,target_branch,base_sha,commit_sha,simulated)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(decision_id) DO NOTHING""",
                (scope.org_id, scope.project_id, scope.task_id, scope.review_id, decision_id, scope.repository,
                 scope.work_branch, scope.target_branch, scope.base_sha, scope.commit_sha, repository.simulated),
            )
            prior = tx.execute("SELECT id FROM deliveries WHERE decision_id=%s", (decision_id,)).fetchone()
    return reconcile(prior["id"], transaction=transaction, repository=repository)
