"""Project-scoped GitHub data API. Only approved objects, refs and PR creation are writable."""

import os
from datetime import UTC, datetime
from urllib.parse import quote

import httpx2

from worklore.goals.scope import digest
from worklore.sources.github import SourceDenied

from . import service, tree

transport = None


class Unavailable(Exception):
    """No usable evidence, including lost responses to a mutating request."""


class Refused(Unavailable):
    """GitHub rejected the request before performing the requested operation."""


class Conflict(Exception):
    """The target is no longer the exact one approved."""


def require(ok, reason):
    if not ok:
        raise Conflict(reason)


class GitHub:
    def __init__(self, ctx, *, writing=False, guard=None):
        binding = ctx.binding
        self.repo = binding.github
        self.repo_id = ctx.policy.github.repository_id
        self.base = binding.ref
        self.branch = ctx.job["branch"]
        self.writing = writing
        self.guard = guard
        tree.branch_name(self.branch)
        kind = "DEVELOPMENT" if writing else "SOURCE"
        self._token = os.getenv(
            f"WORKLORE_{kind}_{binding.org_id.hex.upper()}_{binding.project_id.hex.upper()}_TOKEN"
        )
        if writing and not self._token:
            raise Conflict("未配置此项目的 GitHub 交付凭据")

    def request(self, path, *, method="GET", data=None, missing=False, **params):
        if self.guard and method == "GET":
            self.guard()
        if method != "GET" and not self.writing:
            raise Conflict("同步连接仅允许读取")
        headers = {"Accept": "application/vnd.github+json"}
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        try:
            with httpx2.Client(
                transport=transport, follow_redirects=False, trust_env=False, timeout=20
            ) as client:
                response = client.request(
                    method,
                    "https://api.github.com/repos/" + self.repo + path,
                    headers=headers,
                    params=params,
                    **({"json": data} if data is not None else {}),
                )
            if response.status_code == 404 and missing:
                return None
            if (
                response.status_code == 429
                or response.status_code == 403
                and (response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers)
            ):
                raise Refused("limited")
            if response.status_code in (401, 403, 404):
                raise Refused("denied")
            if response.status_code != (201 if method == "POST" else 200):
                raise Unavailable("unavailable")
            if 'rel="next"' in response.headers.get("link", ""):
                raise Unavailable("incomplete")
            return response.json()
        except (httpx2.HTTPError, ValueError, OSError, RecursionError):
            raise Unavailable("unavailable") from None

    def matches(self, info):
        return isinstance(info, dict) and info.get("id") == self.repo_id and info.get("full_name") == self.repo

    def identity(self):
        try:
            info = self.request("")
        except Refused as exc:
            if not self.writing and str(exc) == "denied":
                raise SourceDenied("GitHub 仓库访问权已失效") from None
            raise
        if not self.matches(info):
            raise SourceDenied("仓库身份已变化")
        if self.writing:
            require(
                not info.get("archived")
                and not info.get("disabled")
                and info.get("permissions", {}).get("push") is True,
                "缺少仓库写入权限",
            )

    def ref(self, name, *, missing=False):
        row = self.request("/git/ref/heads/" + quote(name, safe="/"), missing=missing)
        if row is None and missing:
            return None
        require(row["ref"] == "refs/heads/" + name and row["object"]["type"] == "commit", "分支指向不明确")
        return row["object"]["sha"]

    def pull(self, number):
        pr = self.request(f"/pulls/{number}")
        self.validate_pull(pr, number)
        return pr

    def validate_pull(self, pr, number):
        require(
            type(number) is int
            and number > 0
            and pr["number"] == number
            and self.matches(pr["base"]["repo"])
            and self.matches(pr["head"]["repo"])
            and pr["head"]["ref"] == self.branch
            and pr["base"]["ref"] == self.base
            and pr["html_url"] == f"https://github.com/{self.repo}/pull/{number}",
            "PR 身份、来源或目标已变化",
        )

    def find(self):
        results = self.request(
            "/pulls", state="all", head=self.repo.split("/")[0] + ":" + self.branch, per_page=2
        )
        require(isinstance(results, list) and len(results) <= 1, "工作分支存在多条 PR 记录")
        if results:
            self.validate_pull(results[0], results[0]["number"])
            return self.pull(results[0]["number"])
        return None


def _target(api, req):
    api.identity()
    require(api.ref(api.base) == req["base"], "目标分支的基准已变化，请重新整合验证")
    head = api.ref(api.branch, missing=True)
    pr = api.find()
    if pr:
        require(
            pr["state"] == "open"
            and pr.get("merged") is False
            and pr["head"]["sha"] == head
            and pr["base"]["sha"] == req["base"]
            and pr["title"] == req["title"]
            and (pr["body"] or "").replace("\r\n", "\n") == req["body"],
            "PR 已关闭、改写或提交不匹配",
        )
    if req["action"] == "update":
        require(pr and pr["number"] == req["number"], "原 PR 不再可用")
    return head, pr


def _upload(api, ctx, req, base, candidate, authorized):
    entries = [
        {"path": p, "mode": base["entries"].get(p, ["100644"])[0], "type": "blob", "content": text}
        for p, text in sorted(service.changes(ctx).items())
    ]
    authorized()
    result = api.request("/git/trees", method="POST", data={"base_tree": base["root"], "tree": entries})
    require(result["sha"] == candidate["tree"], "远端文件树与已测候选不一致")
    date = datetime.fromtimestamp(candidate["timestamp"], UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    author = {"name": "Worklore", "email": "worklore@example.org", "date": date}
    authorized()
    result = api.request(
        "/git/commits",
        method="POST",
        data={
            "message": candidate["message"],
            "tree": candidate["tree"],
            "parents": [req["parent"]],
            "author": author,
            "committer": author,
        },
    )
    require(result["sha"] == req["candidate"], "远端生成的提交与批准版本不一致")


def _write_once(api, authorized, stage, path, *, method="POST", data):
    authorized(stage)
    try:
        return api.request(path, method=method, data=data)
    except Refused:
        # Only explicit rejections can release the durable marker. No automatic retries.
        authorized(stage, refused=True)
        raise


def _validate_input(ctx, authorized):
    from . import feedback

    if ctx.job["receipt"]:
        fresh = feedback.observe(ctx, guard=authorized)
        require(digest(fresh) == ctx.repair_digest, "原 PR 反馈或 Issue 有变化，请重新核对")
    elif any(ref.kind == "issue" for ref in ctx.goal.refs):
        api = GitHub(ctx, guard=authorized)
        api.identity()
        require(not any(i["changed"] for i in feedback.issues(ctx, api)), "所选 Issue 已变化，请重新核对")


def deliver(ctx, base, candidate, authorized):
    """Checkpoints commit before network I/O. Lost writes are reconciled by reading the same operation."""
    j = ctx.job
    req = j["approval"]
    previous = j["receipt"]
    update = previous is not None
    expected = previous["sha"] if update else None
    require(
        req == service.approval(ctx) | {"operation": req["operation"]}
        and candidate["sha"] == req["candidate"] == j["report"]["candidate"]
        and candidate["parent"] == (expected or base["sha"]),
        "交付证据或父提交已变化",
    )
    api = GitHub(ctx, writing=True, guard=authorized)
    marks = authorized()
    head, pr = _target(api, req)
    if not update and pr and not marks["pr_started_at"]:
        raise Conflict("工作分支属于其他 PR")
    if head == req["candidate"]:
        require(marks["ref_started_at"], "工作分支已被占用")
    elif marks["ref_started_at"]:
        if head == expected:
            raise Unavailable("unknown_ref")
        raise Conflict("工作分支被其他提交占用")
    else:
        require(head == expected and (update or not pr), "工作分支已被占用或基准变化")
        _validate_input(ctx, authorized)
        _upload(api, ctx, req, base, candidate, authorized)
        _validate_input(ctx, authorized)
        head, pr = _target(api, req)
        require(head == expected and (update or not pr), "写入前分支或 PR 已变化")
        if update:
            result = _write_once(
                api,
                authorized,
                "ref",
                "/git/refs/heads/" + api.branch,
                method="PATCH",
                data={"sha": req["candidate"], "force": False},
            )
        else:
            result = _write_once(
                api,
                authorized,
                "ref",
                "/git/refs",
                method="POST",
                data={"ref": "refs/heads/" + api.branch, "sha": req["candidate"]},
            )
        require(
            result["ref"] == "refs/heads/" + api.branch and result["object"]["sha"] == req["candidate"],
            "远端分支回执不符",
        )
        authorized()
        head, pr = _target(api, req)
        if not update:
            require(not pr, "工作分支已关联其他 PR")
    require(head == req["candidate"], "远端提交已变化")
    if not pr:
        if marks["pr_started_at"]:
            raise Unavailable("unknown_pr")
        _validate_input(ctx, authorized)
        created = _write_once(
            api,
            authorized,
            "pr",
            "/pulls",
            method="POST",
            data={"base": api.base, "head": api.branch, "title": req["title"], "body": req["body"]},
        )
        authorized()
        head, pr = _target(api, req)
        if not pr:
            raise Unavailable("unknown_pr")
        require(pr["number"] == created["number"] and head == req["candidate"], "PR 回执不匹配")
    return {
        "operation": req["operation"],
        "number": pr["number"],
        "url": pr["html_url"],
        "sha": head,
        "branch": api.branch,
        "base": api.base,
        "title": req["title"],
        "body": req["body"],
    }
