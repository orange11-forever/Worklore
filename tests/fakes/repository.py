"""The remote is a temporary bare Git repository. Only the PR API is simulated."""
from types import SimpleNamespace
from uuid import uuid4

from worklore.delivery.port import GitTransport, PrReceipt, assert_target
from worklore.verification.repository import commit, git
from worklore.verification.runner import sample_files


class LocalRepository(GitTransport):
    simulated = True

    def __init__(self, scope, root):
        self.org_id = scope.org_id
        self.project_id = scope.project_id
        self.repository = scope.repository
        self.work_branch, self.target_branch = scope.work_branch, scope.target_branch
        self.writes = []
        self.pr = None
        remote = root.resolve() / (uuid4().hex + ".git")
        self.url = remote.as_uri()
        source = getattr(scope, "source", self.project_id)
        git(source, "init", "--bare", "--template=", str(remote))
        git(source, "push", self.url, scope.base_sha + ":refs/heads/" + self.target_branch)

    @classmethod
    def sample(cls, org, project, root):
        source = uuid4()
        git(source, "init", "--bare", "--template=", ".")
        base = commit(source, sample_files() | {"index.html": "<p>Imported test project</p>"})
        return cls(SimpleNamespace(org_id=org, project_id=project, repository="example/board",
                                   work_branch="wl-128-filter", target_branch="main", source=source, base_sha=base), root)

    def push(self, scope, *, expected=None):
        self.writes.append("push")
        return super().push(scope, expected=expected)

    def find_pr(self, scope):
        assert_target(self, scope)
        return self.pr

    def create_pr(self, scope):
        assert_target(self, scope)
        self.writes.append("create_pr")
        self.pr = PrReceipt(len(self.writes) - 1, f"https://github.com/{self.repository}/pull/1", self.repository,
                            self.work_branch, self.target_branch, self.read_head(self.work_branch), self.read_base())
        return self.pr
