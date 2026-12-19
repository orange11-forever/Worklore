import httpx2
import pytest

from tests.remote_case import approve, configured
from tests.test_development import drain, job, submit
from tests.test_remote_feedback import action, sync
from worklore.development import remote


@pytest.mark.parametrize("loss", ["repo", "delivery"])
def test_loss_of_repository_hides_previous_artifacts(case, tmp_path, monkeypatch, loss):
    s, gh = configured(case, tmp_path, monkeypatch)
    assert s.get(s.dev + "/patch").status_code == 200
    if loss == "repo":
        approve(s)
        gh.error = ("", 404, {})
        assert submit(s, action="sync").status_code == 303
        drain(s)
    else:
        gh.info["id"] += 1
        approve(s)
    assert not s.one("SELECT snapshot_id FROM source_bindings")["snapshot_id"]
    assert s.get(s.dev + "/patch").status_code >= 400
    assert not s.files()


@pytest.mark.parametrize("endpoint", ["/git/refs", "/pulls"])
def test_explicit_limit_allows_same_operation_to_resume(case, tmp_path, monkeypatch, endpoint):
    s, gh = configured(case, tmp_path, monkeypatch)

    def limited(req):
        if req.method == "POST" and req.url.path == gh.prefix + endpoint:
            return httpx2.Response(429, json={}, headers={"Retry-After": "15"})
        return gh.respond(req)

    monkeypatch.setattr(remote, "transport", httpx2.MockTransport(limited))
    approve(s)
    first = job(s)
    assert first["state"] == "unknown"
    monkeypatch.setattr(remote, "transport", gh.transport)
    assert submit(s, action="reconcile").status_code == 303
    drain(s)
    assert job(s)["state"] == "delivered"
    assert job(s)["receipt"]["operation"] == first["approval"]["operation"]
    assert len([p for _, p, _ in gh.writes if p == "/pulls"]) == 1


@pytest.mark.parametrize("update", [False, True])
def test_issue_drift_during_object_upload_stops_ref_write(case, tmp_path, monkeypatch, update):
    s, gh = configured(case, tmp_path, monkeypatch, allow_repair=True)
    if update:
        approve(s)
        gh.checks = [gh.check("failure")]
        sync(s)
        s.answers["develop"]["edits"][1]["text"] = "count=35\n"
        assert action(s, "repair", confirm_scope="yes").status_code == 303
        drain(s)
    initial = gh.head

    def change(path):
        if path == "/git/commits":
            gh.issue_version = "2026-12-19T14:00:00Z"

    gh.after = change
    approve(s, update=update)
    assert job(s)["state"] == "blocked" and gh.head == initial


@pytest.mark.parametrize("decision", ["reject", "cancel"])
def test_discarded_repair_restores_delivered_evidence_and_monitoring(case, tmp_path, monkeypatch, decision):
    s, gh = configured(case, tmp_path, monkeypatch, allow_repair=True, poll=True)
    approve(s)
    first = job(s)
    writes = list(gh.writes)
    gh.checks = [gh.check("failure")]
    sync(s)
    s.answers["develop"]["edits"][1]["text"] = "count=45\n"
    assert action(s, "repair", confirm_scope="yes").status_code == 303
    drain(s)
    assert job(s)["candidate"] != first["candidate"]
    if decision == "reject":
        assert submit(s, action="request", coverage="yes").status_code == 303
    assert submit(s, "chen" if decision == "reject" else "lin", action=decision).status_code == 303
    restored = job(s)
    assert restored["next_sync"] and restored["state"] == "delivered"
    assert restored["attempt"] == 1 and restored["repair_origin"] is None
    for key in ("candidate", "parent_sha", "stamp", "report", "code", "suite", "approval", "receipt"):
        assert restored[key] == first[key]
    gh.pull.update(state="closed", merged=True)
    assert sync(s)["payload"]["pr"] == "merged"
    assert gh.writes == writes
