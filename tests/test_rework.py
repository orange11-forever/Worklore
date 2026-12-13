import pytest

from tests.test_artifacts import Pipeline, code
from worklore.verification.rework import route_result
from worklore.worker import run_once

pytestmark = pytest.mark.usefixtures("runner_image")


def test_direct_rework(case, monkeypatch, tmp_path):
    s = Pipeline(case, monkeypatch, tmp_path, "faulty")
    s.prepare()
    assert run_once(s.tx, s)
    first = s.one("SELECT * FROM verification_reports")
    assert first["passed"] == 3 and not first["success"]
    before = s.task("implement")
    with s.tx() as tx:
        route_result(tx, first["id"])
    assert s.task("implement") == before
    assert before["executor_id"] == s.actors["engineering"].id and before["repair_count"] == 1
    s.answers["implement"] = {"path": "filter.mjs", "source": code("fixed")}
    assert run_once(s.tx, s)
    assert run_once(s.tx, s)
    assert not run_once(s.tx, s)
    assert s.task("implement")["tools_used"] > before["tools_used"]
    with s.tx() as tx:
        rows = tx.execute("SELECT * FROM verification_reports ORDER BY round").fetchall()
        assert [(r["round"], r["passed"]) for r in rows] == [(1, 3), (2, 4)]
        assert rows[1]["success"] and rows[0]["evidence_key"] != rows[1]["evidence_key"]
    assert any(c.role == "implement" and c.inputs.get("failure") for c in s.calls)


def test_rework_limit(case, monkeypatch, tmp_path):
    s = Pipeline(case, monkeypatch, tmp_path, "faulty")
    s.prepare()
    for _ in range(5):
        assert run_once(s.tx, s)
    assert not run_once(s.tx, s)
    task = s.task("implement")
    assert (task["state"], task["responsible_id"], task["repair_count"]) == ("blocked", s.peer.id, 2)
    assert s.one("SELECT count(*) n FROM verification_reports")["n"] == 3
    from fastapi import HTTPException

    from worklore.tasks.control import invalidate_access, reassign

    with s.tx() as tx:
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (task["executor_id"],))
        invalidate_access(tx, s.org)
        tx.execute("UPDATE actors SET enabled=true WHERE id=%s", (task["executor_id"],))
        with pytest.raises(HTTPException):
            reassign(tx, s.owner,task["id"],task["executor_id"],s.owner.id,"不允许额外返工")
    assert not run_once(s.tx,s)


def test_first_pass(case, monkeypatch, tmp_path):
    s = Pipeline(case, monkeypatch, tmp_path)
    s.prepare()
    assert run_once(s.tx, s)
    assert s.task("implement")["repair_count"] == 0
    report = s.one("SELECT * FROM verification_reports")
    assert report["success"] and report["passed"] == 4 and report["tests_passed"]


def test_regressions_must_pass_even_when_all_probes_pass(case, monkeypatch, tmp_path):
    s = Pipeline(case, monkeypatch, tmp_path)
    s.answers["prepare_checks"]["source"] += '\ntest("extra regression", () => assert.fail("failure"));'
    s.prepare()
    assert run_once(s.tx, s)
    report = s.one("SELECT * FROM verification_reports")
    assert report["passed"] == 4 and not report["tests_passed"] and not report["success"]
    assert s.task("implement")["repair_count"] == 1


def test_reconfirm_changed_checks_reopens_verification(case, monkeypatch, tmp_path):
    from worklore.verification import artifacts
    s = Pipeline(case, monkeypatch, tmp_path)
    s.prepare()
    assert run_once(s.tx, s)
    assert s.task("verify")["state"] == "done"
    monkeypatch.setattr(artifacts, "VERSION", "wl128-next")
    s.approve_coverage()
    assert s.task("verify")["state"] == "offered"
    assert s.task("verify")["output_id"] is None
