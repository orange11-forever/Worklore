from dataclasses import replace
from uuid import uuid4

import pytest

from tests.goal_case import confirmed, planned, preview
from tests.test_goal_dispatch import configure_work, finding, node
from tests.test_goal_questions import ask
from tests.test_goal_replan import current, propose
from worklore import worker
from worklore.goals import dispatch, planner, replan


def configure(s):
    configure_work(s)
    s.answers["goal_replan"] = lambda c: {
        "steps": c.inputs["steps"], "reason": "补查变更", "check_ids": [1], "estimated_calls": 3,
    }
    return s


def scope_hold(case):
    s = configure(planned(case))
    qid, lease, _ = ask(s, target=None)
    row = s.one("SELECT version FROM goal_questions WHERE id=%s", (qid,))
    assert s.post(f"{s.goal_path}/questions/{qid}/resolve", choice="change_scope", reason="需重新确认",
                  version=row["version"], preview=preview(s)).status_code == 303
    return s, lease.task_id


@pytest.mark.parametrize("action", ["reassign", "resume"])
def test_scope_hold_controls(case, action):
    s, task = scope_hold(case)
    url = f"{s.goal_path}/steps/{task}/control"

    def submit(op):
        return s.post(url, action=op, reason="转交", executor_id=str(s.agent.id),
                      version=node(s, "inspect_ui")["version"], preview=preview(s))

    if action == "resume":
        assert submit("pause").status_code == 303
    assert submit(action).status_code == 409
    assert s.one("SELECT status FROM goal_questions")["status"] == "change_scope"


@pytest.mark.parametrize("lost_access", [False, True])
def test_scope_hold_survives_replan(case, lost_access):
    s, task = scope_hold(case)
    with s.tx() as tx:
        if lost_access:
            dispatch.expired(tx, tx.execute("SELECT * FROM tasks WHERE id=%s", (task,)).fetchone())
        else:
            replan.enqueue(tx, task, "重新调查")
    if lost_access:
        s.answers["goal_replan"] = lambda c: {
            "steps": [dict(step, executor_id=str(s.agent.id)) if step["key"] == "inspect_ui" else step
                      for step in c.inputs["steps"]],
            "reason": "更换人员", "check_ids": [1], "estimated_calls": 3,
        }
    for _ in range(4):
        worker.run_once(s.tx, s)
    assert node(s, "inspect_query")["state"] == "done"
    assert s.one("SELECT status FROM goal_questions")["status"] == "change_scope"
    assert s.one("SELECT id FROM goal_plans WHERE is_current")["id"] == s.plan_id
    with s.tx() as tx:
        dispatch.close_baseline(tx, s.baseline_id)
    assert s.one("SELECT status FROM goal_questions")["status"] == "closed"


def test_replan_sibling_recovers_verified_label(case):
    s = configure(planned(case))
    for _ in range(4):
        assert worker.run_once(s.tx, s)
    source = s.goal.refs[0].id
    with s.tx() as tx:
        for reason in ("变更甲", "变更乙", "变更丙"):
            replan.enqueue(tx, node(s, "inspect_query")["id"], reason, source_id=source)
    for remaining in (2, 1, 0):
        for _ in range(5):
            worker.run_once(s.tx, s)
        assert s.one("SELECT count(*) n FROM goal_triggers WHERE state='blocked'")["n"] == remaining
        assert ("影响分析已独立核对" in s.get(s.goal_path).text) == (remaining == 0)
        if remaining:
            s.plan_id = s.one("SELECT id FROM goal_plans WHERE is_current")["id"]
            reason = s.one("SELECT reason FROM goal_triggers WHERE state='blocked' LIMIT 1")["reason"]
            with s.tx() as tx:
                replan.enqueue(tx, node(s, "inspect_query")["id"], reason, source_id=source)


@pytest.mark.parametrize("transfer", [False, True])
def test_two_owners_replan(case, transfer):
    s = configure(confirmed(case))
    with s.tx() as tx:
        tx.execute("INSERT INTO project_role_assignments(project_id,org_id,actor_id,role) VALUES (%s,%s,%s,'owner')",
                   (s.project, s.org, s.peer.id))
    token = s.get(s.start, "chen").text.split('name="preview" value="', 1)[1].split('"', 1)[0]
    for step in s.answers["goal_plan"]["steps"]:
        step["responsible_id"] = str(s.peer.id)
    write = replace(s.plan_write, actor=s.peer, preview=token)
    s.plan_id = planner.propose(s.tx, s, write, s.baseline_id)
    if transfer:
        s.answers["goal_replan"] = lambda c: {
            "steps": [dict(step, responsible_id=str(s.owner.id)) for step in c.inputs["steps"]],
            "reason": "换负责人", "check_ids": [1], "estimated_calls": 4,
        }
    with s.tx() as tx:
        replan.enqueue(tx, node(s, "inspect_query")["id"], "补查")
    for _ in range(6):
        worker.run_once(s.tx, s)
    assert s.one("SELECT state FROM goal_triggers")["state"] == ("blocked" if transfer else "applied")
    s.plan_id = s.one("SELECT id FROM goal_plans WHERE is_current")["id"]
    assert all(node(s, k)["responsible_id"] == s.peer.id for k in s.step_keys)


@pytest.mark.parametrize("cause", ["returned", "expired"])
def test_review_displaced_automatic_evidence(case, cause):
    s = configure(planned(case))
    if cause == "returned":
        s.answers["goal_challenge"] = lambda call: finding(call) | {
            "summary": "核对发现遗漏，退回汇总", "verdict": "returned", "rework_keys": ["summary"],
        }
        for _ in range(4):
            assert worker.run_once(s.tx, s)
        s.answers["goal_challenge"] = finding
    else:
        task = node(s, "inspect_ui")
        with s.tx() as tx:
            dispatch.expired(tx, task)
    prior = s.one("SELECT * FROM goal_triggers WHERE source_id IS NULL")
    winner = propose(s)
    with s.tx() as tx:
        s.plan_id = replan.apply(tx, winner, s.plan_id)
    path = f"{s.goal_path}/triggers/{prior['id']}/review"
    assert path in s.get(s.goal_path).text
    assert path not in s.get(s.goal_path, "chen").text
    form = {"preview": preview(s), "version": 2, "command_id": str(uuid4())}
    assert s.post(path, "chen", **form).status_code in (403, 404)
    assert s.post(path, **(form | {"version": 1})).status_code == 409
    assert s.post(path, **(form | {"reason": "替换原来的依据"})).status_code == 422
    for _ in range(2):
        assert s.post(path, **form).status_code == 303
    assert path not in s.get(s.goal_path).text
    assert s.one("SELECT count(*) n FROM goal_triggers WHERE state='pending'")["n"] == 1
    replay = s.one("SELECT * FROM goal_triggers WHERE state='pending'")
    for field in ("task_id", "keys", "reason", "fingerprint", "source_id"):
        assert replay[field] == prior[field]
    assert replay["plan_id"] == s.plan_id
    if cause == "expired":
        s.answers["goal_replan"] = lambda c: {
            "steps": [dict(step, executor_id=str(s.agent.id)) if step["key"] == "inspect_ui" else step
                      for step in c.inputs["steps"]],
            "reason": "换用已授权的替补", "check_ids": [1], "estimated_calls": 4,
        }
    for _ in range(10):
        if not worker.run_once(s.tx, s):
            break
    assert s.one("SELECT state FROM goal_triggers WHERE id=%s", (prior["id"],))["state"] == "closed"
    assert s.one("SELECT auto_changes FROM goal_usage")["auto_changes"] == 2
    assert current(s)["summary"]["repair_count"] == int(cause == "returned")
    assert "影响分析已独立核对" in s.get(s.goal_path).text
