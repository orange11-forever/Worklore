from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.goal_case import confirmed, planned
from worklore.goals import plan, planner
from worklore.goals.scope import record_source


def test_two_investigations_are_independent(case):
    s = planned(case)
    with s.tx() as tx:
        saved = plan.steps(tx, s.plan_id)
        assert plan.validate(tx, s.goal, saved)[-2:] == ("summary", "check")
    assert {r.key for r in saved if not r.requires} == {"inspect_ui", "inspect_query"}
    assert set(next(r.requires for r in saved if r.key == "summary")) == {"inspect_ui", "inspect_query"}
    assert planner.propose(s.tx, s, s.plan_write, s.baseline_id) == s.plan_id
    assert [call.role for call in s.calls].count("goal_plan") == 1


@pytest.mark.parametrize("index,change", [
    (0, {"key": "inspect_query"}), (0, {"requires": ["unknown"]}), (0, {"requires": ["summary"]}),
    (2, {"requires": ["inspect_query"]}), (3, {"check_ids": [2]}), (1, {"source_ids": []}),
    (1, {"source_ids": ["foreign"]}), (0, {"executor_id": "tester"}),
    (2, {"responsible_id": str(uuid4())}), (0, {"operation": "implement"}),
])
def test_plan_rejects_invalid_graph(case, index, change):
    s = confirmed(case)
    if change.get("source_ids") == ["foreign"]:
        with s.tx() as tx:
            project = tx.execute("INSERT INTO projects(org_id,slug,name) VALUES (%s,'other','其他') RETURNING id",
                                 (s.org,)).fetchone()["id"]
            ref = record_source(tx, s.org, project, "instruction", "other", "1", "其他项目")
        change = {"source_ids": [str(ref.id)]}
    if change.get("executor_id") == "tester":
        change = {"executor_id": str(s.actors["testing"].id)}
    s.answers["goal_plan"]["steps"][index].update(change)
    with pytest.raises(HTTPException) as exc:
        planner.propose(s.tx, s, s.plan_write, s.baseline_id)
    assert exc.value.status_code == 409
    assert [call.role for call in s.calls].count("goal_plan") == 2
    assert s.calls[-1].inputs["correction"]
    assert not s.one("SELECT 1 FROM goal_plans")
    assert not s.one("SELECT 1 FROM tasks WHERE baseline_id=%s", (s.baseline_id,))
    assert s.one("SELECT used,reserved FROM goal_usage WHERE brief_id=%s", (s.brief,)) == {"used": 4, "reserved": 0}


def test_stale_plan_on_model_return(case):
    s = confirmed(case)
    output = s.answers["goal_plan"]

    def revoke(call):
        with s.tx() as tx:
            tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (s.actors["engineering"].id,))
        return output

    s.answers["goal_plan"] = revoke
    with pytest.raises(HTTPException):
        planner.propose(s.tx, s, s.plan_write, s.baseline_id)
    assert not s.one("SELECT 1 FROM goal_plans")
    assert s.one("SELECT used,reserved FROM goal_usage WHERE brief_id=%s", (s.brief,)) == {"used": 3, "reserved": 0}


def test_stale_parent_cannot_replace_current_plan(case):
    s = planned(case)
    call_id = s.one("SELECT call_id FROM goal_plans WHERE id=%s", (s.plan_id,))["call_id"]
    with s.tx() as tx:
        current = plan.store(tx, s.goal, s.steps, call_id, "调整分工", parent_id=s.plan_id)
        with pytest.raises(HTTPException) as exc:
            plan.store(tx, s.goal, s.steps, call_id, "迟到的提案", parent_id=s.plan_id)
        assert exc.value.status_code == 409
    assert s.one("SELECT id,version FROM goal_plans WHERE is_current") == {"id": current, "version": 2}


def test_one_correction_can_recover(case):
    s = confirmed(case)
    proposal = s.answers["goal_plan"]
    s.answers["goal_plan"] = lambda call: proposal if call.inputs["correction"] else {"steps": []}
    key = planner.propose(s.tx, s, s.plan_write, s.baseline_id)
    assert s.one("SELECT count(*) AS n FROM goal_plans")["n"] == 1
    assert s.one("SELECT id FROM goal_plans")["id"] == key
    assert [call.role for call in s.calls].count("goal_plan") == 2
