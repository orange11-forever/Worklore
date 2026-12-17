from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.goal_case import planned
from worklore.goals import history, replan
from worklore.tasks import handoff


def current(s):
    with s.tx() as tx:
        return {
            r["key"]: r
            for r in tx.execute(
                """SELECT s.key,t.*,p.id AS plan_id FROM goal_plans p JOIN goal_steps s ON p.id=s.plan_id
               JOIN tasks t ON t.id=s.task_id WHERE is_current AND p.baseline_id=%s""",
                (s.baseline_id,),
            )
        }


def trigger(s, key="inspect_query", reason="页面只显示20条，实际匹配32条"):
    row = current(s)[key]
    with s.tx() as tx:
        return replan.enqueue(tx, row["id"], reason, keys=(key,), source_id=s.goal.refs[0].id)


def propose(s, fact="页面只显示20条，实际匹配32条", **updates):
    s.answers["goal_replan"] = lambda call: (
        {"reason": "根据新的分页证据补查", "steps": call.inputs["steps"], "check_ids": [1], "estimated_calls": 3}
        | updates
    )
    return replan.propose(s.tx, s, current(s)["summary"]["plan_id"], trigger(s, reason=fact))


def test_page_limit_changes_only_affected_nodes(case):
    s = planned(case)
    old = current(s)
    change = propose(s)
    with s.tx() as tx:
        impact = replan.classify(tx, s.plan_id, change)
        assert impact.keep == {"inspect_ui"}
        assert impact.redo == {"inspect_query", "summary", "check"}
        new = replan.apply(tx, change, s.plan_id)
    after = current(s)
    assert new != s.plan_id
    assert after["inspect_ui"]["id"] == old["inspect_ui"]["id"]
    assert all(after[k]["id"] != old[k]["id"] for k in impact.redo)
    assert after["summary"]["state"] == "waiting"
    assert trigger(s) == change.trigger_id
    assert not s.one("SELECT 1 FROM goal_triggers WHERE state='pending'")


def test_kept_source_permutation_preserves_lease(case):
    from tests.test_goal_dispatch import take

    s = planned(case)
    with s.tx() as tx:
        lease = take(tx, s, "inspect_ui")
    steps = [step.model_dump(mode="json") for step in s.steps]
    assert len(steps[0]["source_ids"]) > 1
    steps[0]["source_ids"].reverse()
    change = propose(s, steps=steps)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
        assert handoff.live_task(tx, lease)


@pytest.mark.parametrize("during", [False, True])
def test_manual_assignment_wins(case, during):
    from worklore.tasks import control

    s = planned(case)
    task = current(s)["inspect_ui"]

    def move():
        with s.tx() as tx:
            control.reassign(tx, s.owner, task["id"], s.agent.id, s.owner.id, "人工改派")

    if not during:
        move()

    def echo(call):
        if during:
            move()
        else:
            assert next(step for step in call.inputs["steps"] if step["key"] == "inspect_ui")[
                "executor_id"
            ] == str(s.agent.id)
        return {"steps": call.inputs["steps"], "reason": "补查", "check_ids": [1], "estimated_calls": 3}

    s.answers["goal_replan"] = echo
    change = replan.propose(s.tx, s, s.plan_id, trigger(s))
    with s.tx() as tx:
        if during:
            with pytest.raises(HTTPException):
                replan.apply(tx, change, s.plan_id)
        else:
            replan.apply(tx, change, s.plan_id)
    assert current(s)["inspect_ui"]["executor_id"] == s.agent.id


@pytest.mark.parametrize("when", ["before", "during", "after"])
def test_revoked_peer_not_sent_to_replanner(case, when):
    from tests.test_goal_dispatch import configure_work, finding
    from tests.test_goal_questions import ask, reply_task
    from worklore.goals.questions import Reply, answer
    from worklore.worker import run_once

    s = configure_work(planned(case))
    qid, _, gap = ask(s, "inspect_query", "engineering")
    lease = reply_task(s)
    with s.tx() as tx:
        reply = Reply(
            conclusion="同伴专属内容",
            refs=gap.refs,
            unresolved=[],
            spans=[{"id": gap.refs[0], "first": 1, "last": 1}],
        )
        assert answer(tx, lease, qid, reply) == "resolved"
    s.answers["goal_challenge"] = lambda call: (
        finding(call) | {"summary": "同伴专属内容", "verdict": "returned", "rework_keys": ["summary"]}
    )
    for _ in range(4):
        assert run_once(s.tx, s)
    assert s.one("SELECT reason FROM goal_triggers")["reason"] == "同伴专属内容"

    def revoke():
        with s.tx() as tx:
            tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (s.actors["engineering"].id,))
            assert not history.timeline(tx, s.owner, s.brief)

    def echo(call):
        if when == "during":
            revoke()
        return {"steps": call.inputs["steps"], "reason": "补查", "check_ids": [1], "estimated_calls": 2}

    s.answers["goal_replan"] = echo
    if when == "before":
        revoke()
    assert run_once(s.tx, s)
    assert len([c for c in s.calls if c.role == "goal_replan"]) == int(when != "before")
    assert s.one("SELECT reserved,auto_changes FROM goal_usage") == {
        "reserved": 0,
        "auto_changes": int(when == "after"),
    }
    if when == "after":
        task = current(s)["summary"]["id"]
        with s.tx() as tx:
            assert replan.context(tx, task)[0]["reason"] == "同伴专属内容"
        revoke()
        with s.tx() as tx, pytest.raises(HTTPException):
            replan.context(tx, task)


def test_kept_step_does_not_forward_revoked_peer_reason(case):
    from tests.test_goal_questions import ask, reply_task
    from worklore.goals import dispatch, execution
    from worklore.goals.questions import Reply, answer
    from worklore.tasks import control

    s = planned(case)
    sibling = current(s)["inspect_ui"]
    with s.tx() as tx:
        control.reassign(tx, s.owner, sibling["id"], s.agent.id, s.owner.id, "保留独立调查")
    qid, _, gap = ask(s, "inspect_query", "engineering")
    lease = reply_task(s)
    private = "仅属于查询调查的同伴证据"
    with s.tx() as tx:
        reply = Reply(
            conclusion=private, refs=gap.refs, unresolved=[], spans=[{"id": gap.refs[0], "first": 1, "last": 1}]
        )
        assert answer(tx, lease, qid, reply) == "resolved"

    def quote(call):
        steps = [step | {"reason": call.inputs["reason"]} for step in call.inputs["steps"]]
        return {"steps": steps, "reason": "补查", "check_ids": [1], "estimated_calls": 3}

    s.answers["goal_replan"] = quote
    change = replan.propose(s.tx, s, s.plan_id, trigger(s, reason=private))
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (s.actors["engineering"].id,))
        task = handoff.locked(tx, sibling["id"])
        dispatch.require_step(tx, task)
        call, _ = execution._request(tx, task, dispatch.execution(tx, task["id"]), False)
        assert private not in str(call.inputs)
        assert call.inputs["reason"] == s.steps[0].reason


def test_retired_key_cannot_return_as_another_operation(case):
    s = planned(case)
    steps = [step.model_dump(mode="json") for step in s.steps]
    steps.pop(0)
    steps[1]["requires"] = ["inspect_query"]
    change = propose(s, steps=steps)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
    steps.append(steps[1] | {"key": "inspect_ui"})
    steps[2]["requires"].append("inspect_ui")
    change = propose(s, fact="还有一条证据", steps=steps)
    with s.tx() as tx:
        assert replan.classify(tx, change.parent_id, change).needs_confirmation


def test_two_revisions_have_one_winner(case):
    s = planned(case)
    assert trigger(s) == trigger(s)
    change = propose(s)

    def commit(_):
        try:
            with s.tx() as tx:
                replan.apply(tx, change, s.plan_id)
            return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(commit, range(2))) == [200, 409]
    assert s.one("SELECT count(*) n FROM goal_plans WHERE is_current")["n"] == 1
    assert s.one("SELECT auto_changes FROM goal_usage")["auto_changes"] == 1


def test_old_reply_and_lease_after_replan(case):
    from worklore.goals import dispatch

    s = planned(case)
    old = current(s)
    leases = {}
    with s.tx() as tx:
        for key, actor in (("inspect_query", "coordinator"), ("inspect_ui", "engineering")):
            task = old[key]["id"]
            job = handoff.offer(tx, task, s.actors[actor].id, list(dispatch.inputs(tx, task)))
            leases[key] = handoff.claim(tx, job.id, s.actors[actor])
            assert leases[key]
    change = propose(s)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
        assert not handoff.live_task(tx, leases["inspect_query"])
        assert handoff.live_task(tx, leases["inspect_ui"])


def test_budget_survives_revision(case):
    s = planned(case)
    row = current(s)["inspect_query"]
    with s.tx() as tx:
        tx.execute("UPDATE tasks SET tools_used=4,tool_limit=7 WHERE id=%s", (row["id"],))
    for i in range(3):
        change = propose(s, fact=f"实际匹配{32 + i}条")
        with s.tx() as tx:
            replan.apply(tx, change, change.parent_id)
        row = current(s)["inspect_query"]
        assert (row["tools_used"], row["tool_limit"]) == (4, 7)
    with pytest.raises(HTTPException):
        propose(s, fact="实际匹配35条")
    assert s.one("SELECT auto_changes FROM goal_usage")["auto_changes"] == 3
    assert len([c for c in s.calls if c.role == "goal_replan"]) == 3


def test_expansion_requires_new_baseline(case):
    s = planned(case)
    steps = [step.model_dump(mode="json") for step in s.steps]
    steps[1]["source_ids"].append(str(uuid4()))
    change = propose(s, steps=steps)
    with s.tx() as tx:
        assert replan.classify(tx, s.plan_id, change).needs_confirmation
        with pytest.raises(HTTPException):
            replan.apply(tx, change, s.plan_id)
    assert current(s)["summary"]["plan_id"] == s.plan_id


def test_evidence_retraction_hides_history(case):
    s = planned(case)
    trigger(s)
    with s.tx() as tx:
        assert history.timeline(tx, s.peer, s.brief)
        tx.execute("UPDATE project_shares SET source_version=source_version+1")
        assert not history.timeline(tx, s.peer, s.brief)


def test_added_investigation_invalidates_consumers(case):
    s = planned(case)
    steps = [step.model_dump(mode="json") for step in s.steps]
    steps.append(steps[1] | {"key": "boundary", "purpose": "核对跨页边界"})
    steps[2]["requires"].append("boundary")
    change = propose(s, steps=steps, estimated_calls=4)
    with s.tx() as tx:
        impact = replan.classify(tx, s.plan_id, change)
        assert impact.add == {"boundary"} and impact.keep == {"inspect_ui"}
        replan.apply(tx, change, s.plan_id)
    assert current(s)["boundary"]["state"] == "ready"


def test_rename_does_not_reset_counters(case):
    s = planned(case)
    steps = [step.model_dump(mode="json") for step in s.steps]
    steps[1]["key"] = "new_name"
    steps[2]["requires"] = ["inspect_ui", "new_name"]
    change = propose(s, steps=steps)
    with s.tx() as tx:
        impact = replan.classify(tx, s.plan_id, change)
        assert impact.retire == {"inspect_query"} and impact.add == {"new_name"}
        assert impact.needs_confirmation


def test_stale_reply_is_closed_by_replan(case):
    from tests.test_goal_questions import ask, reply_task
    from worklore.goals.questions import Reply, answer

    s = planned(case)
    qid, _, gap = ask(s, "inspect_query", "engineering")
    reply = reply_task(s)
    change = propose(s)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
    with s.tx() as tx:
        assert answer(tx, reply, qid, Reply(conclusion="旧答复", refs=gap.refs, unresolved=[])) == "stale"
    assert s.one("SELECT status FROM goal_questions")["status"] == "closed"
    assert not s.one("SELECT 1 FROM goal_replies WHERE reply IS NOT NULL")


def test_pause_and_invalid_keys_cannot_be_overridden(case):
    s = planned(case)
    task = current(s)["inspect_query"]
    with s.tx() as tx:
        with pytest.raises(HTTPException):
            replan.enqueue(tx, task["id"], "新的依据", keys=("bogus",))
        handoff.stop(tx, task, "paused", s.owner.id, "等待授权")
    change = propose(s)
    with s.tx() as tx, pytest.raises(HTTPException):
        replan.apply(tx, change, s.plan_id)
    assert current(s)["inspect_query"]["state"] == "paused"
    assert s.one("SELECT state FROM goal_triggers")["state"] == "blocked"


def test_bad_proposal_has_one_correction_and_is_metered(case):
    s = planned(case)
    before = s.one("SELECT used FROM goal_usage")["used"]
    with pytest.raises(HTTPException):
        propose(s, keep=["inspect_query"])
    assert s.one("SELECT used,reserved,auto_changes FROM goal_usage") == {
        "used": before + 2,
        "reserved": 0,
        "auto_changes": 0,
    }
    assert s.one("SELECT state FROM goal_triggers")["state"] == "blocked"


def test_restart_with_uncertain_provider_result_does_not_call_again(case):
    from worklore.goals import dispatch, service

    s = planned(case)
    trigger_id = trigger(s)
    with s.tx() as tx:
        task_id = tx.execute("SELECT task_id FROM goal_executions WHERE internal_id=%s", (trigger_id,)).fetchone()[
            "task_id"
        ]
        offer = handoff.offer(tx, task_id, s.agent.id, list(dispatch.inputs(tx, task_id)))
        lease = handoff.claim(tx, offer.id, s.agent)
        op = uuid4()
        assert service.reserve_model(tx, s.brief, op)
        tx.execute(
            "INSERT INTO goal_step_calls(operation_id,task_id,epoch) VALUES(%s,%s,%s)", (op, task_id, lease.epoch)
        )
        tx.execute(
            "UPDATE tasks SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=%s", (task_id,)
        )
    with pytest.raises(HTTPException):
        replan.propose(s.tx, s, s.plan_id, trigger_id)
    assert not [c for c in s.calls if c.role == "goal_replan"]
    assert s.one("SELECT state FROM goal_triggers")["state"] == "blocked"


def test_replan_last_tool_slot(case):
    s = planned(case)
    trigger_id = trigger(s)
    with s.tx() as tx:
        tx.execute(
            "UPDATE tasks SET tool_limit=1 WHERE id IN (SELECT task_id FROM goal_executions WHERE internal_id=%s)",
            (trigger_id,),
        )
    change = propose(s)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
    assert s.one("SELECT tools_used FROM tasks WHERE id=%s", (change.lease.task_id,))["tools_used"] == 1


def test_idle_executor_lost_then_replaced(case):
    from worklore.goals import dispatch

    s = planned(case)
    old = current(s)
    task = old["inspect_ui"]
    with s.tx() as tx:
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (task["executor_id"],))
        assert not handoff.offer(tx, task["id"], task["executor_id"], list(dispatch.inputs(tx, task["id"])))
    trigger_id = s.one("SELECT id FROM goal_triggers WHERE state='pending'")["id"]
    steps = [step.model_dump(mode="json") for step in s.steps]
    steps[0]["executor_id"] = str(s.agent.id)
    s.answers["goal_replan"] = {
        "steps": steps,
        "reason": "由授权协调者接手调查",
        "estimated_calls": 3,
        "check_ids": [1],
    }
    change = replan.propose(s.tx, s, s.plan_id, trigger_id)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
    after = current(s)
    assert after["inspect_query"]["id"] == old["inspect_query"]["id"]
    assert after["inspect_ui"]["executor_id"] == s.agent.id


def test_revocation_during_replan_preserves_accounting(case):
    s = planned(case)
    before = s.one("SELECT used FROM goal_usage")["used"]

    def revoke(call):
        with s.tx() as tx:
            tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (s.agent.id,))
        return {"steps": call.inputs["steps"], "reason": "迟到", "estimated_calls": 3, "check_ids": [1]}

    s.answers["goal_replan"] = revoke
    with pytest.raises(HTTPException):
        replan.propose(s.tx, s, s.plan_id, trigger(s))
    assert s.one("SELECT used,reserved,auto_changes FROM goal_usage") == {
        "used": before + 1,
        "reserved": 0,
        "auto_changes": 0,
    }
    assert s.one("SELECT state FROM goal_triggers")["state"] == "blocked"


def test_third_return_is_not_a_fresh_outcome(case):
    from worklore.worker import run_once

    s = planned(case)
    result = {"summary": "核对记录", "refs": [str(s.goal.refs[0].id)], "check_ids": [1], "verdict": "observed"}
    s.answers.update(
        goal_investigate=result,
        goal_synthesize=result,
        goal_challenge=result | {"verdict": "returned", "rework_keys": ["summary"]},
        goal_replan=lambda call: {
            "steps": call.inputs["steps"],
            "reason": "补充汇总",
            "check_ids": [1],
            "estimated_calls": 2,
        },
    )
    for _ in range(14):
        if not run_once(s.tx, s):
            break
    assert s.one("SELECT count(*) n FROM goal_findings WHERE verdict='returned'")["n"] == 3
    assert current(s)["summary"]["repair_count"] == 2
    assert s.one("SELECT auto_changes FROM goal_usage")["auto_changes"] == 2
    assert s.one("SELECT count(*) n FROM model_calls WHERE role='goal_replan'")["n"] == 2
    assert s.one("SELECT 1 FROM goal_triggers WHERE state='blocked' AND block_reason LIKE '%%两轮%%'")
