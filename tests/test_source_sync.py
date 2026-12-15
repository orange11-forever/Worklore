import base64
import json

import httpx2
import pytest
from fastapi import HTTPException

from tests.source_case import SourceCase


def test_index_reads_commit_only(case, tmp_path, monkeypatch):
    from worklore.sources.sync import fragments
    s = SourceCase(case, tmp_path, monkeypatch)
    s.enable()
    (s.repo / "src/index.py").write_text("DIRTY_CANARY")
    (s.repo / "src/new.txt").write_text("UNTRACKED_CANARY")
    before = s.git("status", "--porcelain")
    snap = s.refresh()
    assert s.refresh() == snap
    files = s.files()
    assert set(files) == {"src/index.py", "guide.md"}
    ref = files["src/index.py"]
    assert ref.revision == s.sha
    with s.tx() as tx:
        assert fragments(tx, s.owner, ref, 1, 1) == "visible = 32"
        with pytest.raises(HTTPException):
            fragments(tx, s.peer, ref, 1, 1)
        with pytest.raises(HTTPException):
            fragments(tx, s.owner, ref, 0, 1)
    assert s.git("status", "--porcelain") == before
    assert s.git("rev-parse", "HEAD") == s.sha


def test_refresh_cannot_mix_revisions(case, tmp_path, monkeypatch):
    from worklore.sources import local
    s = SourceCase(case, tmp_path, monkeypatch)
    s.enable()
    s.refresh()
    old = s.files()
    collect = local.collect

    def moving(*args, **kwargs):
        snap = collect(*args, **kwargs)
        s.git("commit", "--allow-empty", "-m", "move main")
        return snap

    monkeypatch.setattr(local, "collect", moving)
    with pytest.raises((ValueError, RuntimeError)):
        s.refresh()
    assert s.files() == old
    assert s.one("SELECT status FROM source_bindings")["status"] == "stale"
    s.cfg.write_text(json.dumps({"report": s.config | {"paths": ["private.md"]}}), encoding="utf8")
    with pytest.raises(ValueError):
        s.refresh()


def test_github_issue_pinned_to_repository(case, tmp_path, monkeypatch):
    from worklore.sources import github
    s = SourceCase(case, tmp_path, monkeypatch, github=True)
    s.enable()
    sha = "a" * 40
    path = "/repos/team/report"
    issue = {"number": 7, "repository_url": "https://api.github.com" + path,
             "updated_at": "2026-12-01T12:00:00Z", "title": "导出", "body": "按筛选结果"}
    data = {path: {"full_name": "team/report"},
            path + "/commits/main": {"sha": sha, "commit": {"tree": {"sha": "b"*40}}},
            path + "/git/trees/" + "b"*40: {"tree": [
                {"path": "guide.md", "mode": "100644", "type": "blob", "size": 3,
                 "sha": "c"*40}], "truncated": False},
            path + "/git/blobs/" + "c"*40: {"encoding": "base64","content": base64.b64encode(b"abc").decode()},
            path + "/issues/7": issue}
    methods = set()

    def handler(req):
        methods.add(req.method)
        assert req.url.host == "api.github.com"
        return httpx2.Response(200, json=data[req.url.path])

    monkeypatch.setattr(github, "transport", httpx2.MockTransport(handler))
    s.refresh("github", 7)
    assert {r.kind for r in s.files().values()} == {"file", "issue"}
    assert methods == {"GET"}
    from tests.goal_case import configure, create

    configure(s)
    assert create(s, text="", refs=[s.files()["team/report#7"].id]).startswith("/goals/")
    assert s.calls[-1].inputs["fragments"][0]["text"] == "导出"
    issue["repository_url"] = "https://api.github.com/repos/other/report"
    with pytest.raises(ValueError):
        s.refresh("github", 7)
    issue["repository_url"] = "https://api.github.com" + path
    issue["pull_request"] = {}
    with pytest.raises(ValueError):
        s.refresh("github", 7)
