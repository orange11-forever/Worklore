"""Exercise the signed-in review flow against an actual verified Git snapshot."""
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.test_artifacts import Pipeline
from worklore.worker import run_once

pytestmark = pytest.mark.usefixtures("runner_image")

CHECKS = ["target", "diff", "report", "notes"]


class ReviewCase(Pipeline):
    def verify(self):
        self.prepare()
        assert run_once(self.tx, self)
        self.report = self.one("SELECT * FROM verification_reports")
        assert self.report["success"]
        self.launch = f"/reports/{self.report['id']}/reviews"

    def request(self, **kwargs):
        response = self.post(self.launch, version=self.task("deliver")["version"], **kwargs)
        assert response.status_code == 303, response.text
        self.path = response.headers["location"]
        assert self.path.startswith("/reviews/")
        self.review = self.one("SELECT * FROM review_requests WHERE id=%s", (self.path.split("/")[-1],))
        return self.path

    def decide(self, decision="approve", user="chen", **kwargs):
        data = {"fingerprint": self.review["fingerprint"], "decision": decision,
                "checks": CHECKS if decision == "approve" else []}
        return self.post(self.path + "/decision", user, self.review["review_version"], **(data | kwargs))

    def approve(self):
        from worklore.delivery.approval import check_approval, current_candidate
        self.request()
        assert self.decide().status_code == 303
        self.decision = self.one("SELECT * FROM review_decisions WHERE review_id=%s", (self.review["id"],))
        with self.tx() as tx:
            self.candidate = current_candidate(tx, self.report["id"])
            return check_approval(tx, self.decision["id"], self.candidate)

    def approval_valid(self):
        from worklore.delivery.approval import check_approval
        with self.tx() as tx:
            try:
                # Callers can hold a stale object. The service must consult the database again.
                check_approval(tx, self.decision["id"], self.candidate)
            except HTTPException as exc:
                assert exc.status_code in (403, 404, 409)
                return False
            return True

    def report_reusable(self):
        from worklore.verification.reports import report_reusable
        with self.tx() as tx:
            return report_reusable(tx, self.report["id"])

    def remote_writes(self):
        from worklore.verification.repository import git
        return git(self.project, "ls-remote", "origin").splitlines()


def test_review_requires_session_and_csrf(case):
    client = case.login("chen")
    assert client.status_code == 303
    assert case.post("chen", f"/reports/{uuid4()}/reviews", command_id=str(uuid4()),
                     expected_version=1, csrf_token="bad").status_code == 403
    assert case.post("chen", f"/reviews/{uuid4()}/decision", command_id=str(uuid4()), decision="approve",
                     expected_version=1, fingerprint="a"*64, checks=CHECKS, csrf_token="bad").status_code == 403


def test_no_external_write(case, monkeypatch, tmp_path):
    from worklore.verification.repository import git
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    upstream = tmp_path / "upstream.git"
    git(s.project, "init", "--bare", "--template=", str(upstream))
    git(s.project, "remote", "add", "origin", upstream.as_uri())
    scope = s.approve()
    assert scope.actions == ("push", "create_pr")
    assert scope.commit_sha == s.one("SELECT commit_sha FROM snapshots")["commit_sha"]
    assert s.task("deliver")["state"] == "approved"
    assert not run_once(s.tx, s)
    assert s.remote_writes() == []
    call = s.one("SELECT * FROM model_calls WHERE role='notes'")
    assert call["simulated"] and call["task_id"] and call["actor_id"] == s.actors["coordinator"].id
    assert s.one("SELECT tools_used FROM tasks WHERE id=%s", (call["task_id"],))["tools_used"] == 1


def test_assignment_checklist_and_replay(case, monkeypatch, tmp_path):
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    before = s.task("deliver")["version"]
    assert s.post(s.launch, "chen", before).status_code == 403
    cmd = str(uuid4())
    path = s.request(command_id=cmd)
    assert s.post(s.launch, version=before, command_id=cmd).headers["location"] == path
    assert s.one("SELECT count(*) n FROM model_calls WHERE role='notes'")["n"] == 1
    assert s.get(path, "guest").status_code == 404
    assert path in s.get("/inbox", "chen").text and path not in s.get("/inbox").text
    assert s.decide(user="lin").status_code == 403
    assert s.decide("merge").status_code == 422
    assert s.decide("return", reason=" ").status_code == 422
    assert s.decide(checks=CHECKS[:-1]).status_code == 422
    assert s.decide(fingerprint="b"*64).status_code == 409
    cmd = str(uuid4())
    assert s.decide(command_id=cmd).status_code == 303
    assert s.decide(command_id=cmd).status_code == 303
    assert s.decide("reject", reason="改主意").status_code == 409
    assert s.one("SELECT count(*) n FROM review_decisions")["n"] == 1
    assert path not in s.get("/inbox", "chen").text


def test_return_then_reject(case, monkeypatch, tmp_path):
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    old = s.request()
    assert s.decide("return", reason="补充清除步骤").status_code == 303
    assert s.task("deliver")["state"] == "waiting"
    s.answers["notes"] = {"summary": "清除负责人后仍保留状态。"}
    assert s.request() != old
    assert "补充清除步骤" in s.calls[-1].inputs["feedback"]
    assert s.answers["notes"]["summary"] not in s.get(old).text
    assert s.report_reusable() and s.one("SELECT count(*) n FROM verification_reports")["n"] == 1
    assert s.task("deliver")["state"] == "waiting"
    assert s.decide("reject", reason="终止本次申请").status_code == 303
    assert s.decide().status_code == 409
    assert s.post(s.launch, version=s.task("deliver")["version"]).status_code == 409
    assert s.one("SELECT count(*) n FROM delivery_notes")["n"] == 2


def test_review_invalidation(case, monkeypatch, tmp_path):
    from worklore.delivery.approval import check_approval
    from worklore.verification.reports import report_reusable
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    s.approve()
    with s.tx() as tx, pytest.raises(HTTPException):
        check_approval(tx, s.decision["id"], replace(s.candidate, target_branch="other"))
    for sql in (
        "UPDATE baselines SET checks=ARRAY['改动验收项']",
        "UPDATE snapshots SET commit_sha=repeat('1',40)",
        "UPDATE artifacts SET source='changed' WHERE kind='prepare_checks'",
        "UPDATE verification_reports SET command_digest='new-command'",
        "UPDATE project_repositories SET base_sha=repeat('2',40)",
    ):
        with s.tx() as tx:
            tx.execute(sql)
            assert not report_reusable(tx, s.report["id"]), sql
            with pytest.raises(HTTPException):
                check_approval(tx, s.decision["id"], s.candidate)
            tx.rollback()
    for sql in (
        "UPDATE project_repositories SET work_branch='other'",
        "UPDATE review_decisions SET checklist_version=checklist_version+1",
        """UPDATE review_requests SET scope=jsonb_set(scope,'{actions}','["merge"]')""",
    ):
        with s.tx() as tx:
            tx.execute(sql)
            with pytest.raises(HTTPException):
                check_approval(tx, s.decision["id"], s.candidate)
            tx.rollback()
    s.answers["notes"] = {"summary": "补充清除筛选项的步骤。"}
    s.request()
    assert s.report_reusable() and not s.approval_valid()
    assert s.task("deliver")["state"] == "waiting"
    assert s.decide().status_code == 303
    assert not s.approval_valid()


def test_reassigned_reviewer(case, monkeypatch, tmp_path):
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    s.approve()
    with s.tx() as tx:
        tx.execute("UPDATE workflow_assignments SET reviewer=%s,review_version=review_version+1", (s.owner.id,))
    prior_decision_valid = s.approval_valid()
    assert prior_decision_valid is False
    with s.tx() as tx:
        tx.execute("UPDATE workflow_assignments SET reviewer=%s,review_version=review_version+1", (s.peer.id,))
    assert not s.approval_valid()
    s.approve()
    with s.tx() as tx:
        tx.execute("DELETE FROM project_role_assignments WHERE actor_id=%s AND role='reviewer'", (s.peer.id,))
    assert not s.approval_valid()
    with s.tx() as tx:
        tx.execute("""INSERT INTO project_role_assignments(project_id,org_id,actor_id,role)
                      VALUES (%s,%s,%s,'reviewer')""", (s.project, s.org, s.peer.id))
    assert not s.approval_valid()


def test_stale_review_cannot_be_decided_or_replayed(case, monkeypatch, tmp_path):
    from worklore.projects.access import insert_assignments
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    with s.tx() as tx:
        insert_assignments(tx, s.org, s.project, s.owner.id, {"reviewer"})

    def assign(reviewer, version):
        result = s.post(f"/baselines/{s.base['id']}/assignments", version=version,
                        coverage_owner=str(s.owner.id), technical_owner=str(s.peer.id), reviewer=str(reviewer.id))
        assert result.status_code == 303, result.text

    old = s.request()
    assert s.decide(user="lin").status_code == 403
    assign(s.owner, 1)
    assert s.decide().status_code == 409
    assert s.decide(user="lin").status_code == 403
    assign(s.peer, 2)
    assert s.decide().status_code == 409
    assert old not in s.get("/inbox", "chen").text
    s.request()
    with s.tx() as tx:
        tx.execute("DELETE FROM project_role_assignments WHERE actor_id=%s AND role='reviewer'", (s.peer.id,))
    assert s.decide().status_code == 403
    with s.tx() as tx:
        insert_assignments(tx, s.org, s.project, s.peer.id, {"reviewer"})
    assert s.decide().status_code == 409
    assert not s.one("SELECT id FROM review_decisions")
    s.request()
    cmd = str(uuid4())
    assert s.decide(command_id=cmd).status_code == 303
    assign(s.owner, 3)
    assert s.decide(command_id=cmd).status_code == 409
    assert s.task("deliver")["state"] == "waiting"


def test_v2_supersedes_review_and_reopens_work(case, monkeypatch, tmp_path):
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    s.approve()
    confirm = s.propose(version=4)
    assert s.post(confirm, version=5).status_code == 303
    assert not s.report_reusable() and not s.approval_valid()
    assert s.task("deliver")["state"] == "cancelled"
    s.plan(version=6)
    s.base = s.one("SELECT * FROM baselines WHERE version=2")
    assert s.task("implement")["state"] == "ready" and s.task("verify")["state"] == "waiting"
    assert not s.task("verify")["output_id"]


def test_notes_recheck_and_failure_accounting(case, monkeypatch, tmp_path):
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    version = s.task("deliver")["version"]
    s.answers["notes"] = {"summary": " ", "decision": "approve"}
    assert s.post(s.launch, version=version).status_code == 409
    assert s.one("SELECT status FROM model_calls WHERE role='notes'")["status"] == "blocked"

    def pause_during_call(_call):
        task = s.task("deliver")
        assert s.post(f"/tasks/{task['id']}/control", version=task["version"],
                      action="pause", reason="等待确认").status_code == 303
        return {"summary": "已过期"}

    s.answers["notes"] = pause_during_call
    assert s.post(s.launch, version=version).status_code == 409
    assert s.task("deliver")["state"] == "paused"
    assert not s.one("SELECT id FROM delivery_notes")
    assert not s.one("SELECT id FROM review_requests")
    assert s.one("SELECT tools_used FROM tasks WHERE kind='notes'")["tools_used"] == 2
