import pytest

from tests.remote_case import approve, configured
from tests.test_development import drain, job, submit


@pytest.mark.parametrize("interruption", ["/git/refs", "/pulls"])
def test_request_approval_and_unknown_delivery_reconcile_only_one_pr(case, tmp_path, monkeypatch, interruption):
    s, gh = configured(case, tmp_path, monkeypatch)
    assert submit(s, action="request", coverage="yes", title="x", body="secret = XYZ").status_code >= 400
    assert submit(s, action="request", coverage="yes", title="我的标题", body="我的正文").status_code == 303
    page = s.get(s.goal_path, "chen").text
    assert "我的标题" in page and "我的正文" in page and "team/report" in page and "创建 PR" in page
    assert not gh.writes
    assert submit(s, action="approve").status_code >= 400
    assert submit(s, "chen", action="approve", title="悄悄改标题").status_code >= 400
    assert submit(s, "chen", action="approve").status_code == 303
    gh.fail_after = interruption
    drain(s)
    lost = job(s)
    assert lost["state"] == "unknown"
    assert submit(s, action="reconcile").status_code == 303
    drain(s)
    row = job(s)
    assert row["state"] == "delivered", row["reason"]
    assert row["receipt"]["operation"] == lost["approval"]["operation"]
    assert row["receipt"]["number"] == 41 and gh.head == row["candidate"]
    assert gh.pull["title"] == "我的标题" and gh.pull["body"] == "我的正文"
    assert [p for _, p, _ in gh.writes].count("/pulls") == 1
    assert [p for _, p, _ in gh.writes].count("/git/refs") == 1
    assert not s.git("branch", "--list", "worklore/test")
    assert s.git("show", gh.head + ":private.md") == "PRIVATE_CANARY"
    assert submit(s, action="reconcile").status_code >= 400


@pytest.mark.parametrize("fault", ["occupied", "repo", "revoke", "base"])
def test_remote_preconditions_fail_closed(case, tmp_path, monkeypatch, fault):
    s, gh = configured(case, tmp_path, monkeypatch)
    if fault == "occupied":
        gh.head = "f" * 40
    if fault == "repo":
        gh.info["id"] += 1
    if fault in ("revoke", "base"):

        def change(path):
            if path == "/git/refs":
                if fault == "base":
                    gh.base = "b" * 40
                else:
                    with s.tx() as tx:
                        tx.execute(
                            "DELETE FROM project_role_assignments WHERE actor_id=%s AND role='reviewer'",
                            (s.peer.id,),
                        )

        gh.after = change
    approve(s)
    assert job(s)["state"] == "blocked"
    assert not gh.pull
    if fault in ("occupied", "repo"):
        assert gh.writes == []
