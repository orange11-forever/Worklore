from types import SimpleNamespace

import httpx2
import pytest

from tests.remote_case import approve, configured
from tests.test_development import drain, job, submit
from tests.test_remote_feedback import action, sync
from worklore.development import feedback, remote
from worklore.sources import github


def test_repo_name_cannot_replace_pinned_repository_id(monkeypatch):
    calls = []

    def answer(request):
        calls.append(request.url.path)
        return httpx2.Response(
            200,
            json={
                "full_name": "team/report",
                "id": 999,
                "sha": "a" * 40,
                "commit": {"tree": {"sha": "b" * 40}},
            },
        )

    from uuid import uuid4

    binding = SimpleNamespace(
        github="team/report",
        org_id=uuid4(),
        project_id=uuid4(),
        ref="main",
        development={"github": {"repository_id": 817}},
    )
    monkeypatch.setattr(github, "transport", httpx2.MockTransport(answer))
    with pytest.raises(github.SourceDenied):
        github.head(binding)
    assert calls == ["/repos/team/report"]


def test_review_order_uses_submission_not_draft_id():
    head = "c" * 40
    initial = {
        "id": 51,
        "state": "APPROVED",
        "user": {"id": 3},
        "commit_id": head,
        "submitted_at": "2026-12-01T00:00:00Z",
    }
    later = initial | {"id": 49, "state": "CHANGES_REQUESTED", "submitted_at": "2026-12-02T00:00:00Z"}
    assert feedback.reviews(head, [initial, later])["review"] == "changes_requested"
    assert (
        feedback.reviews(head, [initial, later, later | {"state": "DISMISSED", "id": 52}])["review"]
        == "waiting"
    )


def test_inflight_revoke_stops_subsequent_sync_reads(case, tmp_path, monkeypatch):
    s, gh = configured(case, tmp_path, monkeypatch)
    approve(s)

    def revoke(request):
        response = gh.respond(request)
        if request.url.path.endswith("/check-runs"):
            with s.tx() as tx:
                tx.execute("DELETE FROM source_readers WHERE actor_id=%s", (s.owner.id,))
        return response

    monkeypatch.setattr(remote, "transport", httpx2.MockTransport(revoke))
    assert submit(s, action="sync").status_code == 303
    drain(s)
    assert not job(s)["feedback_id"] and not job(s)["sync_id"]
    assert gh.calls[-1][1].endswith("/check-runs")


def test_ambiguous_pr_post_does_not_repost_without_receipt(case, tmp_path, monkeypatch):
    s, gh = configured(case, tmp_path, monkeypatch)
    calls = []

    def cut(request):
        if request.method == "POST" and request.url.path.endswith("/pulls"):
            calls.append(request.url.path)
            raise httpx2.ReadTimeout("no confirmation")
        return gh.respond(request)

    monkeypatch.setattr(remote, "transport", httpx2.MockTransport(cut))
    approve(s)
    assert job(s)["state"] == "unknown"
    assert submit(s, action="reconcile").status_code == 303
    drain(s)
    assert len(calls) == 1 and not gh.pull and job(s)["state"] == "unknown"


def test_new_issue_after_repair_blocks_old_update(case, tmp_path, monkeypatch):
    s, gh = configured(case, tmp_path, monkeypatch, allow_repair=True)
    approve(s)
    gh.checks = [gh.check("failure")]
    sync(s)
    s.answers["develop"]["edits"][1]["text"] = "count=35\n"
    assert action(s, "repair", confirm_scope="yes").status_code == 303
    drain(s)
    assert job(s)["state"] == "verified"
    gh.issue_version = "2026-12-19T13:02:00Z"
    prior = list(gh.writes)
    approve(s, update=True)
    assert job(s)["state"] == "blocked" and gh.writes == prior
