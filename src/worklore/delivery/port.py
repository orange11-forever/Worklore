"""Repository operations scoped to the target shown to the reviewer."""
import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from worklore.delivery.approval import ACTIONS, ApprovalScope
from worklore.verification.repository import git


class Drift(RuntimeError):
    """The remote result contradicts the approved target."""


@dataclass(frozen=True)
class PushReceipt:
    branch: str
    commit_sha: str


@dataclass(frozen=True)
class PrReceipt:
    number: int
    url: str
    repository: str
    work_branch: str
    target_branch: str
    commit_sha: str
    base_sha: str


class BaseMoved(Drift):
    def __init__(self, receipt: PrReceipt):
        super().__init__("已找到对应 PR，但目标分支已移动，请重新验证")
        self.receipt = receipt


class RepositoryPort(Protocol):
    org_id: UUID
    project_id: UUID
    repository: str
    work_branch: str
    target_branch: str
    simulated: bool

    def read_base(self) -> str: ...
    def read_head(self, branch: str) -> str | None: ...
    def fetch_base(self) -> str: ...
    def push(self, scope: ApprovalScope, *, expected: str | None = None) -> PushReceipt: ...
    def find_pr(self, scope: ApprovalScope) -> PrReceipt | None: ...
    def create_pr(self, scope: ApprovalScope) -> PrReceipt: ...


def assert_target(repo: RepositoryPort, scope: ApprovalScope):
    if (scope.actions != ACTIONS or scope.work_branch == scope.target_branch or
            any(getattr(repo, name) != getattr(scope, name)
                for name in ("org_id", "project_id", "repository", "work_branch", "target_branch"))):
        raise ValueError("连接器与批准范围不一致")


def checked_receipt(receipt: PrReceipt, scope: ApprovalScope) -> PrReceipt:
    if (type(receipt.number) is not int or receipt.number < 1 or receipt.number > 2147483647
            or receipt.url != f"https://github.com/{scope.repository}/pull/{receipt.number}"
            or any(getattr(receipt, name) != getattr(scope, name)
                   for name in ("repository", "work_branch", "target_branch", "commit_sha"))
            or not isinstance(receipt.base_sha, str) or not re.fullmatch("[0-9a-f]{40}", receipt.base_sha)):
        raise Drift("PR 回执与批准范围不一致")
    if receipt.base_sha != scope.base_sha:
        raise BaseMoved(receipt)
    return receipt


class GitTransport:
    """No checkout, credential helper or stored remote. Every ref is explicit."""
    project_id: UUID
    work_branch: str
    target_branch: str
    url: str
    _authorization: str | None = None

    def _git(self, *args):
        return git(self.project_id, "-c", "credential.helper=", "-c", "http.followRedirects=false",
                   "-c", "push.followTags=false", *args, authorization=self._authorization, timeout=45)

    def read_head(self, branch):
        ref = f"refs/heads/{branch}"
        output = self._git("ls-remote", "--refs", self.url, ref).strip()
        if not output:
            return None
        sha, _, name = output.partition("\t")
        if name != ref or not re.fullmatch("[0-9a-f]{40}", sha):
            raise Drift("远端分支记录不匹配")
        return sha

    def read_base(self):
        sha = self.read_head(self.target_branch)
        if not sha:
            raise Drift("目标分支不存在")
        return sha

    def fetch_base(self):
        ref = f"refs/heads/{self.target_branch}"
        sha = self.read_base()
        self._git("fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head", self.url, ref)
        if git(self.project_id, "rev-parse", "--verify", sha + "^{commit}").strip() != sha or self.read_base() != sha:
            raise Drift("导入期间目标分支已移动")
        return sha

    def push(self, scope, *, expected=None):
        assert_target(self, scope)
        ref = f"refs/heads/{scope.work_branch}"
        if not re.fullmatch("[0-9a-f]{40}", scope.commit_sha):
            raise ValueError("提交编号无效")
        # An empty explicit lease requires that the branch does not exist.
        # For an update the service supplies a previously receipted SHA only.
        self._git("push", "--no-verify", "--no-follow-tags", "--recurse-submodules=no",
                  f"--force-with-lease={ref}:{expected or ''}", self.url, f"{scope.commit_sha}:{ref}")
        return PushReceipt(scope.work_branch, scope.commit_sha)
