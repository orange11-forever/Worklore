"""GitHub read adapter. No delivery credentials, user-supplied URLs or redirects."""
import base64
import os
import re
from urllib.parse import quote

import httpx2

from .catalog import Binding
from .content import Entry, Snapshot, collect_tree, safe_text

transport = None


class SourceDenied(ValueError):
    """A previously synchronized source can no longer be authorized."""


def _get(binding, path, **params):
    key = f"WORKLORE_SOURCE_{binding.org_id.hex.upper()}_{binding.project_id.hex.upper()}_TOKEN"
    token = os.getenv(key)
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with httpx2.Client(transport=transport, timeout=20, trust_env=False, follow_redirects=False) as client:
            response = client.get("https://api.github.com/repos/" + binding.github + path,
                                  params=params, headers=headers)
            if response.status_code in (401, 403, 404) and response.headers.get("x-ratelimit-remaining") != "0":
                raise SourceDenied("GitHub 来源权限或可见范围已变更")
            if response.status_code == 200:
                row = response.json()
                if isinstance(row, dict):
                    return row
    except SourceDenied:
        raise
    except (httpx2.HTTPError, ValueError, OSError):
        pass
    raise ValueError("无法读取 GitHub 快照，请检查项目授权、分支和接口限额")


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("无法核对提交或文件版本")
    return value


def head(binding):
    identity = _get(binding, "") if binding.github else {}
    policy = (getattr(binding,"development",None) or {}).get("github")
    if (not binding.github or identity.get("full_name") != binding.github
            or policy and identity.get("id") != policy["repository_id"]):
        raise SourceDenied("GitHub 仓库身份不匹配")
    row = _get(binding, "/commits/" + quote(binding.ref, safe=""))
    return _sha(row.get("sha")), _sha(row["commit"]["tree"]["sha"])


def _issue(binding, number):
    if type(number) is not int or number < 1:
        raise ValueError("Issue 编号无效")
    item = _get(binding, f"/issues/{number}")
    if (item.get("repository_url") != "https://api.github.com/repos/" + binding.github
            or item.get("number") != number or "pull_request" in item or not item.get("updated_at")):
        raise ValueError("只能选用当前仓库中的 Issue")
    body = safe_text((item["title"] + "\n" + (item.get("body") or "")).encode())
    if not body:
        raise ValueError("Issue 含敏感或无效资料")
    return Entry("issue", f"{binding.github}#{number}", item["updated_at"], body)


def collect(binding: Binding, revision: str, issue: int | None, *, tree_sha=None) -> Snapshot:
    if tree_sha is None:
        current, tree_sha = head(binding)
        if current != revision:
            raise ValueError("读取期间基准已经变化")
    tree = _get(binding, "/git/trees/" + _sha(tree_sha), recursive="1")
    entries = [(r["path"], r["mode"], r.get("size", 0), r["sha"])
               for r in tree["tree"] if r["type"] != "tree"]

    def read(oid):
        blob = _get(binding, "/git/blobs/" + _sha(oid))
        if blob.get("encoding") != "base64":
            raise ValueError("文件编码无效")
        return base64.b64decode("".join(blob["content"].split()), validate=True)

    requested = _issue(binding, issue) if issue is not None else None
    return collect_tree(binding, revision, entries, read, requested, truncated=tree.get("truncated", True))
