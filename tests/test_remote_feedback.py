import pytest

from tests.remote_case import approve, configured
from tests.test_development import drain, job, submit
from worklore.development import feedback


def sync(s):
    assert submit(s, action="sync").status_code == 303
    drain(s)
    return s.one("SELECT * FROM development_feedback WHERE id=%s", (job(s)["feedback_id"],))


def action(s, name, **fields):
    return submit(s, action=name, feedback_id=str(job(s)["feedback_id"]), **fields)


def test_manual_feedback_is_read_only_current_and_deduplicated(case, tmp_path, monkeypatch):
    s, gh = configured(case, tmp_path, monkeypatch)
    approve(s)
    assert job(s)["state"] == "delivered"
    assert not job(s)["feedback_id"]
    writes = list(gh.writes)
    assert sync(s)["payload"]["ci"] == "none"
    gh.checks = [gh.check(sha="d" * 40)]
    gh.reviews = [{"id": 23, "commit_id": "d" * 40, "state": "APPROVED", "user": {"id": 3}}]
    stale = sync(s)["payload"]
    assert stale["ci"] != "passed" and stale["review"] != "approved"
    gh.checks.append(gh.check("failure"))
    gh.reviews.append(
        {
            "id": 25,
            "commit_id": gh.head,
            "state": "CHANGES_REQUESTED",
            "user": {"id": 3},
            "submitted_at": "2026-12-19T04:25:00Z",
            "body": "PRIVATE_REVIEW",
        }
    )
    first = sync(s)
    assert first["payload"]["ci"] == "failed" and first["payload"]["review"] == "changes_requested"
    latest = sync(s)
    assert first["id"] == latest["id"] and latest["checked_at"] >= first["checked_at"]
    assert s.get("/inbox").text.count("处理 PR 反馈") == 1
    assert action(s, "repair").status_code >= 400
    assert submit(s, "chen", action="share_summary", feedback_id=str(first["id"])).status_code >= 400
    assert action(s, "share_summary").status_code == 303
    shared = s.get(s.start, "chen").text.split('id="development-summaries"', 1)[1].split("</section>", 1)[0]
    assert "CI 未通过" in shared and "发布未知" in shared
    assert gh.head[:12] in shared and "PR #41" in shared and str(first["id"]) in shared
    assert not any(t in shared for t in ("PRIVATE_REVIEW", "team/report", gh.head, "src/index", "visible ="))
    gh.checks = [gh.check()]
    gh.reviews = []
    current = sync(s)
    assert current["payload"]["ci"] == "passed" and not job(s)["shared_id"]
    assert "处理 PR 反馈" not in s.get("/inbox").text
    assert submit(s, action="share_summary", feedback_id=str(first["id"])).status_code >= 400
    assert action(s, "share_summary").status_code == 303
    assert action(s, "withdraw_summary").status_code == 303
    assert not job(s)["shared_id"]
    for fault, reason in [
        (("/status", 403, {}), "denied"),
        (("/check-runs", 403, {"x-ratelimit-remaining": "0"}), "limited"),
        (("/reviews", 500, {}), "unavailable"),
    ]:
        gh.error = fault
        payload = sync(s)["payload"]
        assert payload["error"] == reason and payload["ci"] == "unknown"
        assert action(s, "share_summary").status_code >= 400
    gh.error = None
    gh.pull.update(state="closed", merged=True)
    assert sync(s)["payload"]["pr"] == "merged"
    assert "已合并" in s.get(s.goal_path).text
    assert gh.writes == writes


def test_polling_stops_on_identity_change_and_respects_revocation(case, tmp_path, monkeypatch):
    s, gh = configured(case, tmp_path, monkeypatch, poll=True, allow_repair=True)
    approve(s)
    assert job(s)["feedback_id"] and job(s)["next_sync"]
    assert not s.one("SELECT next_sync<=clock_timestamp() AS due FROM development_jobs")["due"]
    gh.checks = [gh.check()]
    gh.pull["head"]["sha"] = "a" * 40
    with s.tx() as tx:
        tx.execute("UPDATE development_jobs SET next_sync=clock_timestamp()")
    drain(s)
    row = job(s)
    assert not row["next_sync"]
    assert (
        s.one("SELECT payload FROM development_feedback WHERE id=%s", (row["feedback_id"],))["payload"]["pr"]
        == "drift"
    )
    assert action(s, "repair").status_code >= 400
    count = len(gh.calls)
    with s.tx() as tx:
        tx.execute("DELETE FROM source_readers WHERE actor_id=%s", (s.owner.id,))
        tx.execute("UPDATE development_jobs SET next_sync=clock_timestamp()")
    drain(s)
    assert len(gh.calls) == count and not job(s)["next_sync"]
    assert submit(s, action="sync").status_code >= 400


@pytest.mark.parametrize(
    "check,status,required,expected",
    [
        ([], [], ["build"], "none"),
        (["success"], [], ["build", "lint"], "missing"),
        (["success"], ["pending"], ["build"], "pending"),
        (["success"], ["failure"], [], "failed"),
        (["failure"], ["success"], [], "failed"),
        (["cancelled"], [], [], "failed"),
        (["skipped"], [], ["build"], "pending"),
        ([], ["success"], ["lint"], "passed"),
        (["success"], [], ["build"], "passed"),
    ],
)
def test_required_checks_and_commit_statuses_are_combined(check, status, required, expected):
    head = "a" * 40
    runs = [{"head_sha": head, "id": 1, "name": "build", "status": "completed", "conclusion": v} for v in check]
    states = [{"id": 3, "context": "lint", "state": v} for v in status]
    data = feedback.results(
        head,
        required,
        {"total_count": len(runs), "check_runs": runs},
        {
            "sha": head,
            "statuses": states,
            "state": status[0] if status else "pending",
            "total_count": len(states),
        },
    )
    assert data["ci"] == expected


def test_incomplete_results_never_pass():
    from worklore.development.remote import Unavailable

    with pytest.raises(Unavailable):
        feedback.results(
            "a" * 40,
            [],
            {"total_count": 2, "check_runs": []},
            {"sha": "a" * 40, "statuses": [], "total_count": 0},
        )
    with pytest.raises(Unavailable):
        feedback.results(
            "a" * 40,
            [],
            {"total_count": 0, "check_runs": []},
            {"sha": "b" * 40, "statuses": [], "total_count": 0},
        )
