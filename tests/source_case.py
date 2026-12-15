"""Disposable repositories and service-level grants for source and goal tests."""
import json
import subprocess
from uuid import uuid4

from tests.workflow import Scenario


class SourceCase(Scenario):
    def __init__(self, case, root, monkeypatch, github=False):
        super().__init__(case)
        self.agent = self.actors["coordinator"]
        self.repo = root / "source"
        self.repo.mkdir()
        self.cfg = root / "catalog.json"
        self.config = {"org_id": str(self.org), "project_id": str(self.project),
                       "ref": "main", "paths": ["src", "guide.md"]}
        if github:
            self.config["github"] = "team/report"
        else:
            self.config["local"] = str(self.repo)
            self.git("init", "--initial-branch=main")
            (self.repo / "src").mkdir()
            for path, text in {"src/index.py": "visible = 32\n# next line\n", "guide.md": "全部匹配项",
                               "private.md": "PRIVATE_CANARY", "src/.env": "SECRET_CANARY",
                               "src/leak.txt": "api_key = 'sensitive-canary'"}.items():
                (self.repo / path).write_text(text, encoding="utf8")
            self.git("add", ".")
            self.git("commit", "-m", "fixture")
            self.sha = self.git("rev-parse", "HEAD")
        self.cfg.write_text(json.dumps({"report": self.config}), encoding="utf8")
        monkeypatch.setenv("WORKLORE_SOURCE_CATALOG", str(self.cfg))

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org",
                                        "-c", "core.autocrlf=false", *args], cwd=self.repo, text=True).strip()

    def register(self):
        from worklore.sources import catalog
        with self.tx() as tx:
            self.binding = catalog.register(tx, self.org, self.project, "report")
        return self.binding

    def enable(self):
        from worklore.goals.contracts import WriteRequest
        from worklore.sources import catalog
        self.register()
        with self.tx() as tx:
            v = catalog.approve(tx, WriteRequest(self.owner, uuid4(), 1), self.binding)
            return catalog.enable(tx, WriteRequest(self.owner, uuid4(), v), self.binding,
                                  (self.owner.id, self.agent.id))

    def refresh(self, origin="local", issue=None):
        from worklore.sources.sync import refresh
        return refresh(self.binding, origin=origin, issue=issue, transaction=self.tx)

    def files(self):
        from worklore.sources.sync import available
        with self.tx() as tx:
            return {r.resource: r for r in available(tx, self.owner, self.project)}
