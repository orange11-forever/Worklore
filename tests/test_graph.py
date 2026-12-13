from copy import deepcopy

import pytest
from fastapi import HTTPException

from tests.workflow import Scenario


def test_parallel_ready_set(case):
    s = Scenario(case)
    s.baseline()
    s.plan()
    with s.tx() as tx:
        rows = tx.execute("SELECT * FROM tasks WHERE baseline_id IS NOT NULL").fetchall()
        assert {r["kind"] for r in rows if r["state"] == "ready"} == {"implement", "prepare_checks"}
        assert len(rows) == 4
        dev = next(r for r in rows if r["kind"] == "implement")
        tx.execute("UPDATE tasks SET state='done' WHERE id=%s", (dev["id"],))
    assert s.one("SELECT state FROM tasks WHERE kind='verify'")["state"] == "waiting"
    path = f"/tasks/{dev['id']}"
    assert s.get(path, "guest").status_code == 404
    assert s.post(path + "/comments", "chen", body="请检查清除动作").status_code == 303
    assert "请检查清除动作" in s.get(path).text
    assert s.one("SELECT state FROM tasks WHERE id=%s", (dev["id"],))["state"] == "done"


@pytest.mark.parametrize("error", ["cycle", "missing", "no-human", "bad-agent", "no-verify", "permissions", "duplicate"])
def test_invalid_graph(case, error):
    from worklore.tasks.graph import TaskGraph, accept_graph
    s = Scenario(case)
    baseline = s.baseline()
    nodes = deepcopy(s.plan_data()["nodes"])
    if error == "cycle":
        nodes[0]["depends_on"] = ["verify"]
    elif error == "missing":
        nodes[1]["depends_on"] = ["bad"]
    elif error == "no-human":
        nodes[0].pop("responsible_id")
    elif error == "bad-agent":
        nodes[0]["executor_id"] = str(s.actors["testing"].id)
    elif error == "no-verify":
        nodes.pop(2)
    elif error == "duplicate":
        nodes.append(nodes[0])
    else:
        nodes[0]["permissions"] = ["push"]
    with pytest.raises((ValueError, HTTPException)):
        with s.tx() as tx:
            graph = TaskGraph(baseline_id=baseline["id"], nodes=nodes)
            accept_graph(tx, graph)
    assert s.one("SELECT count(*) n FROM tasks WHERE baseline_id IS NOT NULL")["n"] == 0


def test_pending_revision_survives_stale_plan(case):
    s = Scenario(case)
    s.baseline()
    path = s.propose(version=3)
    s.answers["plan"] = s.plan_data()
    response = s.post(f"/briefs/{s.brief}/plan", version=4, coverage_owner=str(s.owner.id),
                      reviewer=str(s.peer.id), technical_owner=str(s.peer.id))
    assert response.status_code == 409
    assert s.post(path, version=4).status_code == 303


def test_invalid_proposal_replay(case):
    from uuid import uuid4
    s = Scenario(case)
    s.baseline()
    data = s.plan_data()
    data["nodes"].append(data["nodes"][0])
    s.answers["plan"] = data
    command = str(uuid4())
    for _ in range(2):
        response = s.post(f"/briefs/{s.brief}/plan", version=3, command_id=command,
                          coverage_owner=str(s.owner.id), reviewer=str(s.peer.id), technical_owner=str(s.peer.id))
        assert response.status_code == 409
    assert len(s.calls) == 2
    assert s.one("SELECT status FROM model_calls WHERE role='plan'")["status"] == "blocked"
