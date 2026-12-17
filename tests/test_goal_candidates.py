import pytest
from fastapi import HTTPException

from tests.goal_case import confirmed
from worklore.goals import plan, planner


def test_no_candidate_means_no_dispatch(case):
    s = confirmed(case, agents=("coordinator", "engineering"))
    with s.tx() as tx:
        assert not plan.candidates(tx, s.goal, "challenge")
        pool = plan.candidates(tx, s.goal, "investigate")
        assert {c.actor_id for c in pool} == set(s.goal.agents)
        assert all(c.generation and c.workload == 0 for c in pool)
    with pytest.raises(HTTPException) as exc:
        planner.propose(s.tx, s, s.plan_write, s.baseline_id)
    assert "测试" in exc.value.detail
    assert not s.one("SELECT 1 FROM goal_plans")
    assert not s.one("SELECT 1 FROM tasks WHERE baseline_id=%s", (s.baseline_id,))
    assert not any(call.role == "goal_plan" for call in s.calls)
