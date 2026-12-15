from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from tests.goal_case import approval, configure, create, fields
from tests.source_case import SourceCase
from tests.workflow import Scenario


def test_revoke_during_model_call(case, tmp_path, monkeypatch):
    from worklore.goals.contracts import WriteRequest
    from worklore.sources.catalog import disable

    s = configure(SourceCase(case, tmp_path, monkeypatch))
    version = s.enable()
    s.refresh()
    select = s.answers["goal_select"]

    def revoke(call):
        with s.tx() as tx:
            disable(tx, WriteRequest(s.owner, uuid4(), version), s.binding)
        return select(call)

    s.answers["goal_select"] = revoke
    response = s.post(s.start, **fields(s, refs=[s.files()["guide.md"].id]))
    assert response.status_code in (404, 409)
    assert len(s.calls) == 1
    assert not s.one("SELECT 1 FROM baseline_drafts")
    assert s.one("SELECT count(*) AS n FROM model_calls")["n"] == 1
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": 1, "reserved": 0}


def test_double_submit_once(case):
    s = configure(Scenario(case))
    data = fields(s)
    barrier = Barrier(2)

    def send(_):
        barrier.wait(timeout=10)
        return s.post(s.start, **data)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, range(2)))
    assert {r.status_code for r in results} <= {303, 409}
    assert any(r.status_code == 303 for r in results)
    assert len(s.calls) == 2
    response = s.post(s.start, **data)
    assert response.status_code == 303
    assert s.post(s.start, **(data | {"text": "别的目标"})).status_code == 409
    assert len(s.calls) == 2 and s.one("SELECT count(*) AS n FROM baseline_drafts")["n"] == 1
    path = response.headers["location"]
    parameters = approval(s)
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda _: s.post(path + "/confirm", **parameters).status_code, range(2)))
    assert codes == [303, 303]
    assert s.one("SELECT count(*) AS n FROM baselines")["n"] == 1


def test_confirm_only_current_draft(case):
    from worklore.goals.scope import load_goal

    s = configure(Scenario(case))
    path = create(s)
    old = approval(s)
    assert s.post(path + "/confirm", "chen", **old).status_code == 403
    assert s.post(path + "/revise", version=old["expected_version"],
                  **fields(s, text="按当前筛选结果导出")).status_code == 303
    assert s.post(path + "/confirm", **old).status_code == 409
    assert s.post(path + "/confirm", **approval(s)).status_code == 303
    base = s.one("SELECT id FROM baselines")["id"]
    with s.tx() as tx:
        goal = load_goal(tx, s.owner, base)
    assert goal.baseline_id == base and goal.checks == ("不包含内部备注",)
    assert goal.agents == (s.agent.id,) and goal.refs[0].kind == "instruction"
    assert s.post(f"/briefs/{goal.brief_id}/plan", version=4, coverage_owner=str(s.owner.id),
                  reviewer=str(s.peer.id), technical_owner=str(s.peer.id)).status_code == 404
    assert not s.one("SELECT 1 FROM tasks")


def test_zero_allowance_never_contacts_model(case):
    s = configure(Scenario(case))
    with s.tx() as tx:
        tx.execute("UPDATE projects SET tool_call_limit=0 WHERE id=%s", (s.project,))
    result = s.post(s.start, **fields(s))
    assert result.status_code == 409
    assert not s.calls and not s.one("SELECT 1 FROM goal_requests")


def test_actor_switch_after_answer_retains_charge_no_proposal(case):
    s = configure(Scenario(case))
    analyze = s.answers["goal_analyze"]

    def expire(call):
        with s.tx() as tx:
            tx.execute("UPDATE sessions SET context_version=context_version+1 WHERE actor_id=%s", (s.owner.id,))
        return analyze(call)

    s.answers["goal_analyze"] = expire
    assert s.post(s.start, **fields(s)).status_code == 409
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": 2, "reserved": 0}
    assert not s.one("SELECT 1 FROM baseline_drafts")


def test_stale_revision_is_not_sent_and_new_confirmation_replaces_old(case):
    import pytest
    from fastapi import HTTPException

    from worklore.goals.scope import load_goal

    s = configure(Scenario(case))
    path = create(s)
    first = approval(s)
    assert s.post(path + "/confirm", **first).status_code == 303
    base = s.one("SELECT id FROM baselines")["id"]
    assert s.post(path + "/revise", version=first["expected_version"], **fields(s)).status_code == 409
    assert len(s.calls) == 2
    assert s.post(path + "/revise", version=first["expected_version"] + 1, **fields(s)).status_code == 303
    assert s.post(path + "/confirm", **approval(s)).status_code == 303
    with s.tx() as tx, pytest.raises(HTTPException):
        load_goal(tx, s.owner, base)
    assert s.post(path + "/confirm", **first).status_code == 404


def test_cannot_confirm_without_clarification_or_past_budget(case):
    s = configure(Scenario(case))
    original = s.answers["goal_analyze"]
    s.answers["goal_analyze"] = lambda call: original(call) | {"questions": ["导出当前页还是全部？"]}
    path = create(s)
    assert s.post(path + "/confirm", **approval(s)).status_code == 409
    s.answers["goal_analyze"] = original
    assert s.post(path + "/revise", version=2, **fields(s, text="导出全部")).status_code == 303
    assert s.post(path + "/confirm", **(approval(s) | {"model_limit": 1})).status_code == 409
    assert not s.one("SELECT 1 FROM goal_scopes")
