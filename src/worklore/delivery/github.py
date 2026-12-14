"""Project-specific GitHub integration. Only the connector holds the Git token."""
import base64
import os
import re

import httpx2

from worklore.delivery.port import (
    Drift,
    GitTransport,
    PrReceipt,
    assert_target,
    checked_receipt,
)


def _branch(name):
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,120}", name) or ".." in name
            or any(not s or s.startswith(".") or s.endswith((".", ".lock")) for s in name.split("/"))):
        raise ValueError("无效的分支名")
    return name


class GitHub(GitTransport):
    simulated = False

    def __init__(self, org_id, project_id, repository, token, work_branch="wl-128-filter", target_branch="main",
                 *, transport=None):
        if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,99}", repository)
                or repository.lower().endswith((".git", ".")) or ".." in repository
                or repository.lower() == "orange11-forever/worklore"
                or not token or not token.isascii() or not token.isprintable() or " " in token):
            raise ValueError("请为此组织和项目配置独立的 GitHub 测试仓库和凭据")
        self.org_id, self.project_id = org_id, project_id
        self.work_branch, self.target_branch = _branch(work_branch), _branch(target_branch)
        if self.work_branch.casefold() == self.target_branch.casefold():
            raise ValueError("工作分支与目标分支必须不同")
        self.repository, self.url = repository, f"https://github.com/{repository}.git"
        self._authorization = "Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
        self._token, self._transport = token, transport

    @classmethod
    def from_env(cls, org_id, project_id):
        prefix = f"WORKLORE_GITHUB_{org_id.hex.upper()}_{project_id.hex.upper()}_"
        return cls(org_id, project_id, os.getenv(prefix + "REPOSITORY", ""), os.getenv(prefix + "TOKEN", ""),
                   os.getenv(prefix + "WORK_BRANCH", "wl-128-filter"), os.getenv(prefix + "TARGET_BRANCH", "main"))

    def _request(self, method, path, **kwargs):
        try:
            with httpx2.Client(transport=self._transport, trust_env=False, follow_redirects=False, timeout=20) as client:
                response = client.request(method, "https://api.github.com/repos/" + self.repository + path,
                                          headers={"Authorization": "Bearer " + self._token,
                                                   "Accept": "application/vnd.github+json"}, **kwargs)
                if response.status_code == (201 if method == "POST" else 200):
                    return response.json()
        except (httpx2.HTTPError, OSError, ValueError, RecursionError):
            pass
        raise RuntimeError("无法确认 GitHub 响应，请核对仓库权限和网络")

    def preflight(self):
        data = self._request("GET", "")
        if (not isinstance(data, dict) or data.get("full_name") != self.repository
                or data.get("archived") or data.get("disabled")
                or not isinstance(data.get("permissions"), dict) or data["permissions"].get("push") is not True):
            raise RuntimeError("无法确认测试仓库身份和写入权限")
        pulls = self._request("GET", "/pulls", params={"per_page": 1})
        if not isinstance(pulls, list) or len(pulls) > 1:
            raise RuntimeError("无法读取 PR 列表")
        return self.read_base()

    def _receipt(self, item, scope):
        try:
            head, base = item["head"], item["base"]
            if item["state"] != "open" or head["repo"]["full_name"] != base["repo"]["full_name"]:
                raise Drift("PR 已关闭或不属于同一仓库")
            return checked_receipt(PrReceipt(item["number"], item["html_url"], base["repo"]["full_name"],
                                             head["ref"], base["ref"], head["sha"], base["sha"]), scope)
        except (KeyError, TypeError, IndexError):
            raise RuntimeError("无法核对 GitHub PR 回执") from None

    def find_pr(self, scope):
        assert_target(self, scope)
        # Do not overlook a closed or retargeted PR after a lost response.
        items = self._request("GET", "/pulls", params={
            "state": "all", "head": self.repository.split("/")[0] + ":" + self.work_branch, "per_page": 2,
        })
        if not isinstance(items, list) or len(items) > 1:
            raise Drift("工作分支存在多条或不明确的 PR 记录")
        return self._receipt(items[0], scope) if items else None

    def create_pr(self, scope):
        assert_target(self, scope)
        item = self._request("POST", "/pulls", json={
            "head": self.work_branch, "base": self.target_branch,
            "title": "WL-128 · 任务列表支持按负责人筛选",
            "body": f"Worklore · 已核对提交 `{scope.commit_sha}`，等待仓库评审。",
        })
        return self._receipt(item, scope)
