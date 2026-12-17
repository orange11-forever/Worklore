from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException

from tests.goal_case import confirmed, planned, preview
from tests.workflow import Scenario
from worklore import worker
from worklore.tasks import handoff


def node(s, key):
    return s.one("""SELECT t.* FROM goal_steps s JOIN tasks t ON t.id=s.task_id
                    WHERE s.plan_id=%s AND s.key=%s""", (s.plan_id, key))


def finding(call):
    return {"summary": "有项目依据，建议检查分页", "refs": [call.inputs["sources"][0]["id"]],
            "check_ids": [1], "gaps": [], "verdict": "verified" if call.role == "goal_challenge" else "observed"}


def configure_work(s):
    for op in ("investigate", "synthesize", "challenge"):
        s.answers["goal_" + op] = finding
    return s


def take(tx, s, key):
    from worklore.goals.dispatch import inputs

    task = node(s, key)
    refs = list(inputs(tx, task["id"]))
    job = handoff.offer(tx, task["id"], task["executor_id"], refs)
    actor = next(a for a in s.actors.values() if a.id == task["executor_id"])
    return handoff.claim(tx, job.id, actor)


def test_first_done_does_not_open_join(case):
    s = configure_work(planned(case))
    assert node(s, "summary")["state"] == "waiting"
    assert worker.run_once(s.tx, s)
    assert node(s, "summary")["state"] == "waiting"
    assert worker.run_once(s.tx, s)
    assert node(s, "summary")["state"] == "ready"
    assert worker.run_once(s.tx, s)
    assert node(s, "check")["state"] == "ready"
    assert worker.run_once(s.tx, s)
    assert not worker.run_once(s.tx, s)
    assert s.one("SELECT count(*) n FROM goal_findings")["n"] == 4
    assert len(next(c for c in s.calls if c.role == "goal_synthesize").inputs["predecessors"]) == 2
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": 7, "reserved": 0}


def test_two_workers_one_lease(case):
    from worklore.goals.dispatch import inputs

    s = planned(case)
    task = node(s, "inspect_ui")
    with s.tx() as tx:
        source = list(inputs(tx, task["id"]))
        with pytest.raises(HTTPException):
            handoff.offer(tx, task["id"], task["executor_id"], source[:-1])
        job = handoff.offer(tx, task["id"], task["executor_id"], source)
    barrier = Barrier(2)

    def claim_one(_):
        with s.tx() as tx:
            barrier.wait(timeout=15)
            return handoff.claim(tx, job.id, s.actors["engineering"]) is not None

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(claim_one, range(2))) == 1


def test_goal_never_reaches_wl128_runner(case, monkeypatch):
    from worklore.verification import pipeline
    monkeypatch.setattr(pipeline, "execute", lambda *args: pytest.fail("unexpected repository access"))
    s = configure_work(planned(case))
    assert worker.run_once(s.tx, s)
    assert s.calls[-1].role == "goal_investigate"
    assert not s.one("SELECT 1 FROM project_repositories")
    assert not s.one("SELECT 1 FROM verification_reports")


def test_legacy_uniqueness_survives(case):
    s = Scenario(case)
    s.baseline()
    s.plan()
    with s.tx() as tx, pytest.raises(psycopg.errors.UniqueViolation):
        tx.execute("""INSERT INTO tasks(org_id,project_id,brief_id,baseline_id,kind,executor_id,responsible_id,state)
                      SELECT org_id,project_id,brief_id,baseline_id,kind,executor_id,responsible_id,state
                      FROM tasks WHERE kind='implement'""")


def test_plan_route_controls_and_visibility(case):
    s = confirmed(case)
    args = {"baseline_id": str(s.baseline_id), "preview": preview(s), "version": s.plan_write.expected_version}
    assert s.post(s.goal_path + "/plans", "chen", **args).status_code == 403
    assert s.post(s.goal_path + "/plans", **args).status_code == 303
    s.plan_id = s.one("SELECT id FROM goal_plans")["id"]
    task = node(s, "inspect_ui")
    assert "检查页面" in s.get(s.goal_path).text
    assert s.get(f"/tasks/{task['id']}").status_code == 404
    path = s.goal_path + f"/steps/{task['id']}/control"
    args = {"version": task["version"], "action": "pause", "reason": "待核对", "preview": preview(s), "command_id": str(uuid4())}
    assert s.post(path, "chen", **args).status_code == 403
    assert s.post(path, **args).status_code == s.post(path, **args).status_code == 303
    assert node(s, "inspect_ui")["state"] == "paused"
    assert s.post(path, version=task["version"]+1, action="reassign", reason="换人",
                  executor_id=str(s.actors["testing"].id), preview=preview(s)).status_code in (403, 409, 422)
    assert node(s, "inspect_ui")["state"] == "paused"
    assert s.post(path, version=task["version"]+1, action="resume", reason="继续",
                  preview=preview(s)).status_code == 303
    assert node(s, "inspect_ui")["state"] == "ready"
