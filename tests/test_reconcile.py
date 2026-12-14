"""Real ref updates, interrupted responses, and durable receipts across requests."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest


def deliver(s, scope, repo):
    from worklore.delivery.service import deliver as start
    return start(scope.decision_id, transaction=s.tx, repository=repo)


def recover(s, operation, repo):
    from worklore.delivery.reconcile import reconcile
    return reconcile(operation.id, transaction=s.tx, repository=repo)


def after(monkeypatch, repo, action, effect):
    original = getattr(repo, action)

    def wrapped(*args, **kwargs):
        receipt = original(*args, **kwargs)
        effect()
        return receipt

    monkeypatch.setattr(repo, action, wrapped)


def lost():
    raise TimeoutError("secret-remote-error")


def test_target_moves_after_push(approved, monkeypatch):
    s, scope, repo = approved
    after(monkeypatch, repo, "push", lambda: monkeypatch.setattr(repo, "read_base", lambda: "a" * 40))
    result = deliver(s, scope, repo)
    assert repo.writes == ["push"] and result.status == "needs_review"
    assert s.one("SELECT pushed_at FROM deliveries")["pushed_at"]
    assert recover(s, result, repo).status == "needs_review"
    assert repo.writes == ["push"]


@pytest.mark.parametrize("action", ["create_pr", "push"])
def test_response_lost(approved, monkeypatch, action):
    s, scope, repo = approved
    with monkeypatch.context() as patch:
        after(patch, repo, action, lost)
        operation = deliver(s, scope, repo)
        assert operation.status == "unknown"
        assert "secret-remote-error" not in str(s.one("SELECT * FROM deliveries"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: recover(s, operation, repo), range(2))
    assert first == second and first.status == "delivered" and first.pr_number == 1
    assert repo.writes == ["push", "create_pr"]
    assert s.one("SELECT count(*) n FROM deliveries WHERE pr_number IS NOT NULL")["n"] == 1


def test_unavailable_or_ambiguous_never_resends(approved, monkeypatch):
    s, scope, repo = approved
    with monkeypatch.context() as patch:
        patch.setattr(repo, "create_pr", lambda scope: lost())
        operation = deliver(s, scope, repo)
        assert operation.status == "unknown"
        patch.setattr(repo, "read_base", lost)
        assert recover(s, operation, repo).status == "unknown"
    assert recover(s, operation, repo).status == "unknown"
    assert repo.writes == ["push"]
    assert "人工核对" in s.get(f"/deliveries/{operation.id}").text
    assert s.get(f"/deliveries/{operation.id}", "guest").status_code == 404
    assert f"/deliveries/{operation.id}" in s.get("/inbox").text


@pytest.mark.parametrize("action", ["push", "create_pr"])
def test_cancel_during_request(approved, monkeypatch, action):
    s, scope, repo = approved

    def cancel():
        task = s.task("deliver")
        assert s.post(f"/tasks/{task['id']}/control", version=task["version"],
                      action="cancel", reason="暂停外部写入").status_code == 303

    after(monkeypatch, repo, action, cancel)
    operation = deliver(s, scope, repo)
    assert operation.status == "cancelled"
    assert s.task("deliver")["state"] == "cancelled"
    assert repo.writes == (["push"] if action == "push" else ["push", "create_pr"])
    assert s.one("SELECT pushed_at FROM deliveries")["pushed_at"]
    assert bool(operation.pr_number) == (action == "create_pr")
    assert repo.read_head(scope.work_branch) == scope.commit_sha
    assert recover(s, operation, repo) == operation


def test_revoked_between_remote_steps(approved, monkeypatch):
    s, scope, repo = approved

    def revoke():
        with s.tx() as tx:
            tx.execute("DELETE FROM project_role_assignments WHERE actor_id=%s AND role='reviewer'", (s.peer.id,))

    after(monkeypatch, repo, "push", revoke)
    assert deliver(s, scope, repo).status == "needs_review"
    assert repo.writes == ["push"]


def test_unknown_branch_is_untouched(approved):
    from worklore.verification.repository import git
    s, scope, repo = approved
    git(s.project, "push", repo.url, scope.base_sha + ":refs/heads/" + scope.work_branch)
    assert deliver(s, scope, repo).status == "needs_review"
    assert repo.writes == [] and repo.read_head(scope.work_branch) == scope.base_sha


def test_wrong_receipt_is_not_success(approved, monkeypatch):
    s, scope, repo = approved
    create = repo.create_pr
    monkeypatch.setattr(repo, "create_pr", lambda scope: replace(create(scope), commit_sha="c" * 40))
    assert deliver(s, scope, repo).status == "needs_review"
    assert not s.one("SELECT id FROM deliveries WHERE delivered_at IS NOT NULL")


def test_pr_created_while_target_moves_retains_link(approved, monkeypatch):
    from worklore.delivery.port import checked_receipt

    s, scope, repo = approved
    create = repo.create_pr

    def moved(scope):
        return checked_receipt(replace(create(scope), base_sha="b" * 40), scope)

    monkeypatch.setattr(repo, "create_pr", moved)
    operation = deliver(s, scope, repo)
    assert operation.status == "needs_review"
    assert operation.pr_number == 1 and operation.pr_url == repo.pr.url
    assert recover(s, operation, repo) == operation
    assert repo.writes == ["push", "create_pr"]
    assert s.task("deliver")["state"] != "done"


def test_reapproval_can_finish_a_known_partial_push(approved, monkeypatch):
    s, scope, repo = approved
    with monkeypatch.context() as patch:
        after(patch, repo, "push", lambda: patch.setattr(repo, "read_base", lambda: "b" * 40))
        first = deliver(s, scope, repo)
        assert first.status == "needs_review"
    fresh = s.approve()
    assert fresh.decision_id != scope.decision_id
    completed = deliver(s, fresh, repo)
    assert completed.status == "delivered"
    assert repo.writes == ["push", "create_pr"]
    assert recover(s, first, repo).status == "needs_review"


def test_unrelated_brief_cannot_take_over_the_work_branch(approved):
    from tests.test_artifacts import code
    from worklore.worker import run_once

    s, scope, repo = approved
    assert deliver(s, scope, repo).status == "delivered"
    s.path = f"/projects/{s.project}"
    s.base = s.baseline()
    s.plan()
    s.answers["implement"] = {"path": "filter.mjs", "source": code("fixed") + "// Another request\n"}
    s.prepare()
    assert run_once(s.tx, s)
    s.report = s.one("SELECT * FROM verification_reports WHERE baseline_id=%s", (s.base["id"],))
    s.launch = f"/reports/{s.report['id']}/reviews"
    other = s.approve()
    result = deliver(s, other, repo)
    assert result.status == "needs_review"
    assert repo.writes == ["push", "create_pr"]
    assert repo.read_head(scope.work_branch) == scope.commit_sha


@pytest.mark.parametrize("lost_update", [False, True])
def test_approved_update_reuses_open_pr(approved, monkeypatch, lost_update):
    from tests.test_artifacts import code
    from worklore.worker import run_once

    s, scope, repo = approved
    first = deliver(s, scope, repo)
    assert first.status == "delivered"
    assert s.post(s.propose(version=4), version=5).status_code == 303
    s.plan(version=6)
    s.base = s.one("SELECT * FROM baselines WHERE version=2")
    s.answers["implement"] = {"path": "filter.mjs", "source": code("fixed") + "// V2\n"}
    s.prepare()
    assert run_once(s.tx, s)
    s.report = s.one("SELECT * FROM verification_reports WHERE baseline_id=%s", (s.base["id"],))
    s.launch = f"/reports/{s.report['id']}/reviews"
    new = s.approve()
    assert new.commit_sha != scope.commit_sha
    after(monkeypatch, repo, "push",
          lambda: setattr(repo, "pr", replace(repo.pr, commit_sha=repo.read_head(new.work_branch))))
    if lost_update:
        after(monkeypatch, repo, "push", lost)
        operation = deliver(s, new, repo)
        assert operation.status == "unknown"
        previous = repo.pr
        repo.pr = None
        assert recover(s, operation, repo).status == "unknown"
        assert repo.writes == ["push", "create_pr", "push"]
        repo.pr = previous
        second = recover(s, operation, repo)
    else:
        second = deliver(s, new, repo)
    assert second.status == "delivered" and second.pr_number == first.pr_number
    assert repo.writes == ["push", "create_pr", "push"]
