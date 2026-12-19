"""GitHub's HTTP boundary backed by a disposable real Git object store."""

import base64
import json
import subprocess
from datetime import datetime
from pathlib import Path

import httpx2

from tests.test_development import drain, green, job, prepare, start, submit
from worklore.sources import github


class Remote:
    repository = "team/report"
    branch = "worklore/test"
    identity = 817
    issue_version = "2026-12-16T00:00:00Z"

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.writes = []
        self.calls = []
        self.head = None
        self.pull = None
        self.fail_after = None
        self.error = None
        self.checks = []
        self.statuses = []
        self.reviews = []
        self.after = None
        self.info = {"full_name": self.repository, "id": self.identity, "permissions": {"push": True}}

    def bind(self, s, policy):
        self.s = s
        self.base = s.sha
        self.prefix = "/repos/" + self.repository
        self.root = s.git("rev-parse", "HEAD^{tree}")
        self.entries = []
        self.blobs = {}
        for line in s.git("-c", "core.quotePath=false", "ls-tree", "-r", "HEAD").splitlines():
            meta, path = line.split("\t")
            mode, kind, sha = meta.split()
            blob = subprocess.check_output(["git", "cat-file", "blob", sha], cwd=s.repo)
            self.entries.append({"path": path, "type": kind, "mode": mode, "sha": sha, "size": len(blob)})
            self.blobs[sha] = base64.b64encode(blob).decode()
        self.transport = httpx2.MockTransport(self.respond)
        self.monkeypatch.setattr(github, "transport", self.transport)
        from worklore.development import remote

        self.monkeypatch.setattr(remote, "transport", self.transport)
        self.monkeypatch.setenv(
            f"WORKLORE_DEVELOPMENT_{s.org.hex.upper()}_{s.project.hex.upper()}_TOKEN", "delivery-only"
        )
        self.monkeypatch.setenv(
            f"WORKLORE_SOURCE_{s.org.hex.upper()}_{s.project.hex.upper()}_TOKEN", "read-only"
        )
        s.config.pop("local")
        s.config["github"] = self.repository
        policy["github"] = {
            "repository_id": self.identity,
            "required_checks": ["build"],
            "poll_seconds": 300,
            "repair": True,
        }

    def endpoint(self, sha, branch):
        return {"sha": sha, "ref": branch, "repo": self.info.copy()}

    def object_response(self, request, data):
        # Verify GitHub payloads against git plumbing, without a checkout.
        if request.url.path.endswith("/trees"):
            assert data["base_tree"] == self.root
            import os

            env = os.environ | {"GIT_INDEX_FILE": str(Path(self.s.repo).parent / "scratch.index")}

            def git(*args, raw=None):
                return (
                    subprocess.check_output(["git", *args], cwd=self.s.repo, env=env, input=raw)
                    .decode()
                    .strip()
                )

            git("read-tree", self.root)
            for entry in data["tree"]:
                blob = git("hash-object", "-w", "--stdin", raw=entry["content"].encode())
                git("update-index", "--add", "--cacheinfo", entry["mode"], blob, entry["path"])
            return {"sha": git("write-tree")}
        assert data["parents"] == [self.head or self.base]
        at = int(datetime.fromisoformat(data["author"]["date"]).timestamp())
        ident = f"Worklore <worklore@example.org> {at} +0000"
        assert data["committer"] == data["author"]
        assert data["author"]["email"] == "worklore@example.org" and data["author"]["name"] == "Worklore"
        raw = f"tree {data['tree']}\nparent {data['parents'][0]}\nauthor {ident}\ncommitter {ident}\n\n{data['message']}"
        sha = subprocess.check_output(
            ["git", "hash-object", "-t", "commit", "-w", "--stdin"], input=raw.encode(), cwd=self.s.repo
        )
        return {"sha": sha.decode().strip()}

    def respond(self, req):
        assert req.url.host == "api.github.com" and req.url.path.startswith(self.prefix)
        path = req.url.path[len(self.prefix) :]
        method = req.method
        self.calls.append((method, path))
        auth = req.headers.get("authorization")
        assert auth in ("Bearer read-only", "Bearer delivery-only")
        if method != "GET":
            assert auth == "Bearer delivery-only"
            data = json.loads(req.content)
            self.writes.append((method, path, data))
            if path in ("/git/trees", "/git/commits"):
                result = self.object_response(req, data)
            elif path in ("/git/refs", "/git/refs/heads/" + self.branch):
                if method == "POST":
                    assert not self.head and data["ref"] == "refs/heads/" + self.branch
                else:
                    assert self.pull and data["force"] is False
                self.head = data["sha"]
                if self.pull:
                    self.pull["head"] = self.endpoint(self.head, self.branch)
                result = self.ref()
            elif path == "/pulls":
                assert not self.pull and data["head"] == self.branch and data["base"] == "main"
                result = self.pull = {
                    "number": 41,
                    "state": "open",
                    "merged": False,
                    "head": self.endpoint(self.head, self.branch),
                    "base": self.endpoint(self.base, "main"),
                    "html_url": "https://github.com/team/report/pull/41",
                    "title": data["title"],
                    "body": data["body"],
                }
            else:
                raise AssertionError("unexpected write " + path)
            if self.after:
                self.after(path)
            if self.fail_after == path:
                self.fail_after = None
                raise httpx2.ReadTimeout("lost reply")
            return httpx2.Response(201 if method == "POST" else 200, json=result)
        if self.error and path.endswith(self.error[0]):
            return httpx2.Response(self.error[1], headers=self.error[2], json={})
        if not path:
            result = self.info
        elif path == "/commits/main":
            result = {"sha": self.base, "commit": {"tree": {"sha": self.root}}}
        elif path == "/git/trees/" + self.root:
            result = {"truncated": False, "tree": self.entries}
        elif path.startswith("/git/blobs/"):
            result = {"encoding": "base64", "content": self.blobs[path.split("/")[-1]]}
        elif path == "/issues/9":
            result = {
                "number": 9,
                "repository_url": "https://api.github.com" + self.prefix,
                "title": "名单",
                "state": "open",
                "body": "显示匹配人数",
                "updated_at": self.issue_version,
            }
        elif path == "/git/ref/heads/main":
            result = {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.base}}
        elif path == "/git/ref/heads/" + self.branch:
            if not self.head:
                return httpx2.Response(404, json={})
            result = self.ref()
        elif path == "/pulls":
            assert req.url.params.get("head") == "team:" + self.branch and req.url.params.get("state") == "all"
            result = [self.pull] if self.pull else []
        elif path == "/pulls/41":
            result = self.pull
        elif path == f"/commits/{self.head}/check-runs":
            result = {"total_count": len(self.checks), "check_runs": self.checks}
        elif path == f"/commits/{self.head}/status":
            result = {
                "total_count": len(self.statuses),
                "statuses": self.statuses,
                "sha": self.head,
                "state": self.statuses[0]["state"] if self.statuses else "pending",
            }
        elif path == "/pulls/41/reviews":
            result = self.reviews
        else:
            raise AssertionError("unexpected request " + path)
        return httpx2.Response(200, json=result)

    def ref(self):
        return {"ref": "refs/heads/" + self.branch, "object": {"type": "commit", "sha": self.head}}

    def check(self, conclusion="success", sha=None, name="build"):
        return {
            "id": 22,
            "name": name,
            "head_sha": sha or self.head,
            "status": "completed",
            "conclusion": conclusion,
            "completed_at": "2026-12-19T04:23:00Z",
        }


def configured(case, tmp_path, monkeypatch, *, allow_repair=False, poll=False, real_checks=False):
    gh = Remote(monkeypatch)
    s = prepare(case, tmp_path, monkeypatch, remote=gh.bind)
    if not real_checks:
        monkeypatch.setattr("worklore.development.checks.run", green)
    if allow_repair:
        s.start_fields["allow_repair"] = "yes"
    if poll:
        s.start_fields["poll"] = "yes"
    start(s)
    drain(s)
    assert job(s)["state"] == "verified", job(s)["reason"]
    assert gh.writes == []
    return s, gh


def approve(s, *, update=False):
    fields = {} if update else {"title": "名单数量与筛选一致", "body": "新增回归，等待团队审核。"}
    assert submit(s, action="request", coverage="yes", **fields).status_code == 303
    assert submit(s, "chen", action="approve").status_code == 303
    drain(s)
