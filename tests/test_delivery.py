"""The human decision authorizes exactly one repository and tested commit."""
import json
from dataclasses import replace
from uuid import uuid4

import httpx2
import pytest
from fastapi import HTTPException


def test_scoped_delivery(approved):
    from worklore.delivery.service import deliver

    s, scope, repo = approved
    result = deliver(scope.decision_id, transaction=s.tx, repository=repo)
    assert result.status == "delivered" and result.pr_number == 1
    assert result == deliver(scope.decision_id, transaction=s.tx, repository=repo)
    assert repo.writes == ["push", "create_pr"]
    assert s.one("SELECT count(*) n FROM deliveries WHERE pr_number IS NOT NULL")["n"] == 1
    assert s.task("deliver")["state"] == "done"
    assert repo.read_head("main") == scope.base_sha
    assert repo.read_head("wl-128-filter") == scope.commit_sha
    assert repo.read_head("other") is None


def test_repository_scope_isolation(approved):
    from worklore.delivery.service import deliver

    s, scope, repo = approved
    for field, value in (("org_id", uuid4()), ("project_id", uuid4()), ("repository", "other/repo"),
                         ("target_branch", "elsewhere"), ("work_branch", "main")):
        prior = getattr(repo, field)
        setattr(repo, field, value)
        with pytest.raises((HTTPException, ValueError)):
            deliver(scope.decision_id, transaction=s.tx, repository=repo)
        setattr(repo, field, prior)
    with pytest.raises(HTTPException):
        deliver(uuid4(), transaction=s.tx, repository=repo)
    with s.tx() as tx:
        tx.execute("DELETE FROM project_role_assignments WHERE actor_id=%s AND role='reviewer'", (s.peer.id,))
    with pytest.raises(HTTPException):
        deliver(scope.decision_id, transaction=s.tx, repository=repo)
    assert repo.writes == []
    assert not s.one("SELECT id FROM deliveries")


def test_only_configured_repository(monkeypatch):
    from worklore.delivery.github import GitHub

    org, project = uuid4(), uuid4()
    prefix = f"WORKLORE_GITHUB_{org.hex.upper()}_{project.hex.upper()}_"
    monkeypatch.setenv(prefix + "TOKEN", "private-repository-token")
    for name in ("", "orange11-forever/Worklore", "org/../repo", "org/repo.git", "user@host/r", "org/r?"):
        monkeypatch.setenv(prefix + "REPOSITORY", name)
        with pytest.raises(ValueError):
            GitHub.from_env(org, project)
    monkeypatch.setenv(prefix + "REPOSITORY", "example/board")
    repo = GitHub.from_env(org, project)
    assert "private-repository-token" not in repr(repo)
    with pytest.raises(ValueError):
        GitHub.from_env(uuid4(), project)
    monkeypatch.setenv(prefix + "WORK_BRANCH", "main")
    with pytest.raises(ValueError):
        GitHub.from_env(org, project)


def test_github_protocol_and_receipts(approved):
    from worklore.delivery.github import GitHub

    _, scope, _ = approved
    scope = replace(scope, repository="team/test-board")
    calls = []
    response = {
        "number": 21, "html_url": "https://github.com/team/test-board/pull/21", "state": "open",
        "head": {"repo": {"full_name": scope.repository}, "ref": "wl-128-filter", "sha": scope.commit_sha},
        "base": {"repo": {"full_name": scope.repository}, "ref": "main", "sha": scope.base_sha},
    }

    def handle(request):
        assert request.url.host == "api.github.com"
        assert request.url.path == "/repos/team/test-board/pulls"
        assert request.headers["authorization"] == "Bearer test-token"
        assert "test-token" not in str(request.url)
        calls.append(request.method)
        if request.method == "GET":
            assert request.url.params["head"] == "team:wl-128-filter"
            return httpx2.Response(200, json=[response])
        assert request.method == "POST"
        data = json.loads(request.content)
        assert data["base"] == "main" and data["head"] == "wl-128-filter"
        assert "PRIVATE-CANARY" not in request.content.decode()
        return httpx2.Response(201, json=response)

    repo = GitHub(scope.org_id, scope.project_id, scope.repository, "test-token",
                  transport=httpx2.MockTransport(handle))
    assert repo.create_pr(scope).number == 21
    assert repo.find_pr(scope).number == 21
    with pytest.raises(ValueError):
        repo.create_pr(replace(scope, org_id=uuid4()))
    assert calls == ["POST", "GET"]
    for invalid in ({"html_url": "https://elsewhere.example/pull/21"}, {"state": "closed"},
                    {"head": response["head"] | {"sha": "f" * 40}},
                    {"base": response["base"] | {"repo": {"full_name": "another/repo"}}}):
        original = response.copy()
        response.update(invalid)
        with pytest.raises(RuntimeError):
            repo.find_pr(scope)
        response.update(original)


def test_import_read_only_base(case, monkeypatch, tmp_path):
    from tests.fakes.repository import LocalRepository
    from tests.workflow import Scenario
    from worklore.delivery.service import import_base
    from worklore.verification.repository import ensure_repository, git, read_tree

    s = Scenario(case)
    monkeypatch.setenv("WORKLORE_OBJECTS", str(tmp_path / "objects"))
    repo = LocalRepository.sample(s.org, s.project, tmp_path)
    base = import_base(repo, transaction=s.tx)
    assert repo.writes == [] and base == repo.read_base()
    with s.tx() as tx:
        record = ensure_repository(tx, s.project)
        assert record["base_sha"] == base and record["repository"] == repo.repository
        assert set(read_tree(s.project, base)) == {"tasks.json", "index.html", "filter.mjs"}
    assert not git(s.project, "remote")
    assert import_base(repo, transaction=s.tx) == base
    assert s.one("SELECT version FROM project_repositories")["version"] == 1


@pytest.mark.usefixtures("runner_image")
def test_independent_rework_trial(case, monkeypatch, tmp_path):
    from tests.fakes.repository import LocalRepository
    from tests.test_artifacts import FIXTURES, Pipeline, code
    from worklore.delivery.service import import_base
    from worklore.worker import run_once

    s = Pipeline(case, monkeypatch, tmp_path, version="faulty")
    repo = LocalRepository.sample(s.org, s.project, tmp_path)
    with pytest.raises(ValueError):
        import_base(repo, transaction=s.tx, rework=FIXTURES / "fixed.mjs")
    import_base(repo, transaction=s.tx, rework=FIXTURES / "faulty.mjs")
    s.prepare()
    assert run_once(s.tx, s)
    assert s.one("SELECT passed FROM verification_reports WHERE round=1")["passed"] == 3
    s.answers["implement"] = {"path": "filter.mjs", "source": code("fixed")}
    assert run_once(s.tx, s) and run_once(s.tx, s)
    assert s.one("SELECT success FROM verification_reports WHERE round=2")["success"]
    first, second = [c for c in s.calls if c.role == "implement"]
    assert "rework" in first.input_refs and "rework" not in second.input_refs
    assert second.inputs["failure"]["source"] == code("faulty")
    assert not repo.writes and not s.one("SELECT id FROM deliveries")


def test_stale_approval_does_not_starve_other_deliveries(approved, fresh_dsn, monkeypatch, capsys):
    from types import SimpleNamespace

    from worklore import cli
    from worklore.delivery.github import GitHub

    s, scope, repo = approved
    # Another pending delivery in the same project lost its approval before this pass.
    s.path = f"/projects/{s.project}"
    other = s.baseline()
    s.plan()
    with s.tx() as tx:
        tx.execute("""UPDATE tasks SET state='approved',output_id=gen_random_uuid(),
                      created_at=created_at-interval '1 day' WHERE kind='deliver' AND baseline_id=%s""",
                   (other["id"],))
    monkeypatch.setattr(cli, "transaction", s.tx)
    monkeypatch.setenv("WORKLORE_DATABASE_URL", fresh_dsn)
    monkeypatch.setattr(GitHub, "from_env", lambda *args: repo)
    monkeypatch.setenv("WORKLORE_CONNECTOR_ORG", str(scope.org_id))
    monkeypatch.setenv("WORKLORE_CONNECTOR_PROJECT", str(scope.project_id))
    cli._connect(SimpleNamespace(import_base=False, import_rework=None, reconcile=None))
    assert repo.writes == ["push", "create_pr"]
    assert "delivered" in capsys.readouterr().out
