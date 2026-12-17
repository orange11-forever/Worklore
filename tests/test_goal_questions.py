from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.goal_case import planned, preview
from worklore import worker
from worklore.goals import decisions, operations, questions
from worklore.goals.contracts import WriteRequest
from worklore.goals.questions import Gap, Reply
from worklore.tasks import handoff


def claim(s, tx, task):
    from worklore.goals.dispatch import inputs

    assert task["state"] == "ready"
    actor = next(a for a in s.actors.values() if a.id == task["executor_id"])
    job = handoff.offer(tx, task["id"], actor.id, list(inputs(tx, task["id"])))
    return handoff.claim(tx, job.id, actor)


def start(s, key):
    with s.tx() as tx:
        task = tx.execute("SELECT t.* FROM tasks t JOIN goal_steps g ON g.task_id=t.id "
                          "WHERE g.plan_id=%s AND g.key=%s", (s.plan_id, key)).fetchone()
        return claim(s, tx, task)


def ask(s, key="inspect_ui", target="coordinator"):
    lease = start(s, key)
    gap = Gap(check_id=1, fact="export", question="导出是否包含内部备注？",
              refs=[s.goal.refs[0].id], candidates=[s.actors[target].id] if target else [],
              impact="决定可见列")
    with s.tx() as tx:
        qid = questions.ask(tx, lease, gap)
    return qid, lease, gap


def reply_task(s):
    with s.tx() as tx:
        task = tx.execute("SELECT t.* FROM tasks t JOIN goal_executions e ON e.task_id=t.id "
                          "WHERE e.operation='reply' AND t.state='ready'").fetchone()
        questions.check_reply(tx, task)
        return claim(s, tx, task)


def state(s, lease):
    return s.one("SELECT state FROM tasks WHERE id=%s", (lease.task_id,))["state"]


def test_peer_evidence_resumes_only_waiter(case):
    s = planned(case)
    qid, waiter, gap = ask(s)
    independent = start(s, "inspect_query")
    with s.tx() as tx:
        assert handoff.complete(tx, independent, uuid4())
    assert state(s, independent) == "done" and state(s, waiter) == "waiting"
    lease = reply_task(s)
    with s.tx() as tx:
        assert questions.answer(tx, lease, qid, Reply(conclusion="不含", refs=gap.refs,
                                                       spans=[{"id": gap.refs[0], "first": 1, "last": 1}],
                                                       unresolved=[])) == "resolved"
        assert not decisions.inbox(tx, s.owner)
        assert questions.context(tx, waiter.task_id)[0]["conclusion"] == "不含"
    assert state(s, waiter) == "ready" and state(s, independent) == "done"
    assert s.one("SELECT count(*) n FROM goal_replies")["n"] == 1


def test_no_privilege_in_question(case):
    s = planned(case)
    _qid, waiter, _ = ask(s, target="chen")
    assert not s.one("SELECT 1 FROM goal_replies")
    with s.tx() as tx:
        assert not decisions.inbox(tx, s.peer)
        assert not decisions.for_goal(tx, s.peer, s.baseline_id)
        assert len(decisions.inbox(tx, s.owner)) == 1
    assert "PRIVATE-CANARY" not in s.get(s.goal_path).text
    assert state(s, waiter) == "waiting"


def test_reassigned_requester_reuses_round_limit_not_old_answers(case):
    s = planned(case)
    qid, waiter, gap = ask(s)
    original = reply_task(s)
    for target, peer in (("coordinator", "engineering"), ("engineering", "coordinator")):
        version = s.one("SELECT version FROM tasks WHERE id=%s", (waiter.task_id,))["version"]
        write = WriteRequest(s.owner, uuid4(), version, preview(s))
        with s.tx() as tx:
            operations.intervene(tx, write, s.brief, waiter.task_id, "reassign", "重新安排", s.actors[target].id)
        next_id, waiter, _ = ask(s, target=peer)
        assert next_id == qid
        with s.tx() as tx:
            assert questions.answer(tx, original, qid, Reply(
                conclusion="旧结果", refs=gap.refs, unresolved=[],
                spans=[{"id": gap.refs[0], "first": 1, "last": 1}])) == "stale"
            questions.unavailable_reply(tx, original.task_id)
            assert not questions.context(tx, waiter.task_id)
            assert len(decisions.inbox(tx, s.owner)) == (1 if target == "engineering" else 0)
    assert s.one("SELECT count(*) n FROM goal_replies")["n"] == 2


def test_reassigned_human_question_fences_original_form(case):
    s = planned(case)
    qid, waiter, _ = ask(s, target=None)
    old_version = s.one("SELECT version FROM goal_questions WHERE id=%s", (qid,))["version"]
    version = s.one("SELECT version FROM tasks WHERE id=%s", (waiter.task_id,))["version"]
    write = WriteRequest(s.owner, uuid4(), version, preview(s))
    with s.tx() as tx:
        operations.intervene(tx, write, s.brief, waiter.task_id, "reassign", "重新安排", s.actors["coordinator"].id)
    assert ask(s, target=None)[0] == qid
    with s.tx() as tx:
        assert len(decisions.inbox(tx, s.owner)) == 1
        old = WriteRequest(s.owner, uuid4(), old_version, write.preview)
        with pytest.raises(HTTPException) as exc:
            decisions.resolve(tx, old, qid, "clarify", "旧决定")
        assert exc.value.status_code == 409


@pytest.mark.parametrize("key", ["inspect_ui", "inspect_query"])
def test_downstream_reviewer_cannot_supply_evidence(case, key):
    s = planned(case)
    ask(s, key, target="testing")
    assert not s.one("SELECT 1 FROM goal_replies")
    with s.tx() as tx:
        assert len(decisions.inbox(tx, s.owner)) == 1


def test_missing_and_partial_spans_are_insufficient(case):
    s = planned(case)
    qid, waiter, gap = ask(s)
    refs = [r.id for r in s.goal.refs]
    assert len(refs) > 1
    for expected, spans in (("follow_up", []), ("needs_human", [{"id": gap.refs[0], "first": 1, "last": 1}])):
        lease = reply_task(s)
        with s.tx() as tx:
            assert questions.answer(tx, lease, qid, Reply(
                conclusion="不含", refs=refs, spans=spans, unresolved=[])) == expected
            assert not questions.context(tx, waiter.task_id)
    assert state(s, waiter) == "waiting"


@pytest.mark.parametrize("cycle", [False, True])
def test_cycle_or_two_empty_answers_escalates_once(case, cycle):
    s = planned(case)
    qid, _, _ = ask(s)
    if cycle:
        ask(s, "inspect_query", "engineering")
    else:
        for expected in ("follow_up", "needs_human"):
            lease = reply_task(s)
            with s.tx() as tx:
                assert questions.answer(tx, lease, qid, Reply(
                    conclusion="未知", refs=[], unresolved=["缺少约定"])) == expected
        assert s.one("SELECT count(*) n FROM goal_replies")["n"] == 2
    with s.tx() as tx:
        assert len(decisions.inbox(tx, s.owner)) == 1


def test_duplicate_after_restart(case):
    s = planned(case)
    qid, waiter, gap = ask(s)
    with s.tx() as tx:
        assert questions.ask(tx, waiter, gap) == qid
    assert s.one("SELECT count(*) n FROM goal_replies")["n"] == 1
    lease = reply_task(s)
    with pytest.raises(HTTPException), s.tx() as tx:
        questions.answer(tx, lease, qid, Reply(conclusion="伪造来源", refs=[uuid4()], unresolved=[]))
    with s.tx() as tx:
        questions.close(tx, [waiter.task_id])
        assert questions.answer(tx, lease, qid, Reply(conclusion="迟到", refs=gap.refs,
                                                       unresolved=[])) == "stale"
    assert state(s, waiter) == "waiting" and state(s, lease) == "cancelled"


@pytest.mark.parametrize("choice", ["clarify", "change_scope"])
def test_reassigned_human_and_old_form(case, choice):
    s = planned(case)
    qid, waiter, _ = ask(s, target=None)
    url = f"{s.goal_path}/questions/{qid}/resolve"
    version = s.one("SELECT version FROM goal_questions WHERE id=%s", (qid,))["version"]
    form = {"choice": choice, "reason": "仅导出公开列", "version": version, "preview": preview(s)}
    assert s.post(url, "chen", **form).status_code in (403, 404, 409)
    assert s.post(url, **form).status_code == 303
    assert s.post(url, **form).status_code in (403, 404, 409)
    assert s.one("SELECT count(*) n FROM baselines")["n"] == 1
    assert state(s, waiter) == ("ready" if choice == "clarify" else "waiting")
    with s.tx() as tx:
        assert not decisions.inbox(tx, s.owner)
        if choice == "clarify":
            assert questions.context(tx, waiter.task_id)[0]["kind"] == "decision"


def test_share_question_only_goes_to_current_sharer(case):
    s = planned(case)
    waiter = start(s, "inspect_ui")
    ref = next(r.id for r in s.goal.refs if r.kind == "share")
    gap = Gap(check_id=1, fact="columns", question="能否说明已分享的列？", impact="确定导出范围",
              refs=[ref], share_ref=ref, candidates=[])
    with s.tx() as tx:
        qid = questions.ask(tx, waiter, gap)
        assert not decisions.inbox(tx, s.owner)
        assert len(decisions.inbox(tx, s.peer)) == 1
        item, = decisions.for_goal(tx, s.peer, s.baseline_id)
        assert item["id"] == qid and "PRIVATE-CANARY" not in str(item)
        tx.execute("UPDATE project_role_assignments SET grant_id=gen_random_uuid() "
                   "WHERE project_id=%s AND actor_id=%s", (s.project, s.peer.id))
        assert not decisions.inbox(tx, s.peer)
    assert state(s, waiter) == "waiting"


def test_human_receipt_is_bound_to_current_authority(case):
    s = planned(case)
    qid, waiter, _ = ask(s, target=None)
    version = s.one("SELECT version FROM goal_questions WHERE id=%s", (qid,))["version"]
    write = WriteRequest(s.owner, uuid4(), version, preview(s))
    with s.tx() as tx:
        ref = decisions.resolve(tx, write, qid, "clarify", "只显示公开列")
        assert decisions.resolve(tx, write, qid, "clarify", "只显示公开列") == ref
        assert questions.input_ids(tx, waiter.task_id) == (ref,)
        assert tx.execute("SELECT kind FROM evidence_versions WHERE id=%s", (ref,)).fetchone()["kind"] == "decision"
        tx.execute("UPDATE project_role_assignments SET grant_id=gen_random_uuid() "
                   "WHERE project_id=%s AND actor_id=%s", (s.project, s.owner.id))
        with pytest.raises(HTTPException):
            decisions.resolve(tx, write, qid, "clarify", "只显示公开列")
        with pytest.raises(HTTPException):
            questions.context(tx, waiter.task_id)


def test_conflicting_reply_does_not_wake_waiter(case):
    s = planned(case)
    qid, waiter, gap = ask(s)
    lease = reply_task(s)
    with s.tx() as tx:
        assert questions.answer(tx, lease, qid, Reply(
            conclusion="资料相互矛盾", conflict=True, refs=gap.refs, unresolved=[])) == "needs_human"
        assert len(decisions.inbox(tx, s.owner)) == 1
        assert not questions.context(tx, waiter.task_id)
    assert state(s, waiter) == "waiting"


def test_revoked_peer_escalates_once_and_late_reply_cannot_advance(case):
    s = planned(case)
    qid, waiter, gap = ask(s)
    lease = reply_task(s)
    with s.tx() as tx:
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (lease.executor_id,))
        assert not handoff.current(tx, lease)
        questions.unavailable_reply(tx, lease.task_id)
        questions.unavailable_reply(tx, lease.task_id)
        assert questions.answer(tx, lease, qid, Reply(
            conclusion="迟到的结论", refs=gap.refs, unresolved=[])) == "stale"
        assert len(decisions.inbox(tx, s.owner)) == 1
        assert not questions.context(tx, waiter.task_id)
    assert state(s, waiter) == "waiting"


def test_reply_keeps_human_pause_and_checks_spans(case):
    s = planned(case)
    qid, waiter, gap = ask(s)
    lease = reply_task(s)
    with s.tx() as tx:
        handoff.stop(tx, handoff.locked(tx, waiter.task_id), "paused", s.owner.id, "暂停调查")
    reply = Reply(conclusion="仅公开列", refs=gap.refs, unresolved=[],
                  spans=[{"id": gap.refs[0], "first": 1, "last": 200}])
    with pytest.raises(HTTPException), s.tx() as tx:
        questions.answer(tx, lease, qid, reply)
    reply.spans[0].last = 1
    with s.tx() as tx:
        assert questions.answer(tx, lease, qid, reply) == "resolved"
    assert state(s, waiter) == "paused"


@pytest.mark.parametrize("text", ["api_key=example", "nul\x00text"])
def test_unsafe_reply_is_invalid(text):
    with pytest.raises(ValueError):
        Reply(conclusion=text, refs=[], unresolved=[])


@pytest.mark.parametrize("documented", [False, True])
def test_worker_question_cycle(case, documented):
    s = planned(case)

    def investigate(call):
        refs = [call.inputs["sources"][0]["id"]]
        gaps = []
        if call.inputs["key"] == "inspect_ui" and not call.inputs["answers"]:
            gaps.append({"question": "导出范围如何确定？", "fact": "export", "refs": refs,
                         "check_id": 1, "candidates": [str(s.actors["coordinator"].id)], "impact": "列范围"})
        return {"summary": "核对导出列", "verdict": "observed", "check_ids": [1], "refs": refs, "gaps": gaps}

    def answer(call):
        ref = call.inputs["sources"][0]["id"]
        return {"conclusion": "按已分享说明" if documented else "资料不足",
                "refs": [ref] if documented else [],
                "spans": [{"id": ref, "first": 1, "last": 1}] if documented else [],
                "unresolved": [] if documented else ["范围"]}

    s.answers.update(goal_investigate=investigate, goal_reply=answer)
    for _ in range(4):
        assert worker.run_once(s.tx, s)
    assert "PRIVATE-CANARY" not in str(s.calls)
    replies = [c for c in s.calls if c.role == "goal_reply"]
    assert len(replies) == (1 if documented else 2)
    first = replies[0].inputs["question"]
    assert first["fact"] == "export" and first["round"] == 1 and not first["unresolved"]
    if not documented:
        second = replies[1].inputs["question"]
        assert second == first | {"round": 2, "unresolved": ["范围"]}
        assert replies[1].goal != replies[0].goal
        assert replies[1].inputs["allowed_refs"] == replies[0].inputs["allowed_refs"]
    with s.tx() as tx:
        assert len(decisions.inbox(tx, s.owner)) == (0 if documented else 1)
    if documented:
        assert any(c.inputs["answers"] for c in s.calls if c.role == "goal_investigate")
