from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.goal_case import confirmed, planned, preview
from tests.test_goal_dispatch import configure_work, finding, node
from tests.test_goal_questions import ask, reply_task
from worklore import worker
from worklore.goals import dispatch, planner, questions, replan
from worklore.tasks import handoff


def test_no_conflicted_candidates_in_prompt_or_controls(case):
    from worklore.goals.workspace import panel
    s = configure_work(planned(case))
    request = next(c for c in s.calls if c.role == "goal_plan")
    check = s.actors["testing"].id
    assert str(check) not in {c["actor_id"] for c in request.inputs["candidates"]["investigate"]}
    with s.tx() as tx:
        brief = tx.execute("SELECT * FROM briefs WHERE id=%s", (s.brief,)).fetchone()
        pending = panel(tx, s.owner, brief, True)
        assert all(check not in step["candidates"] for step in pending["steps"])
    assert worker.run_once(s.tx, s)
    assert str(check) not in s.calls[-1].inputs["peers"]


@pytest.mark.parametrize("origin", ["inspect_ui", "check"])
def test_reviewer_reassignment_cannot_use_prior_peer(case, origin):
    from tests.goal_case import configure
    from tests.workflow import Scenario
    from worklore.agents.registry import seed_agent
    from worklore.projects.access import insert_assignments

    s = configure(Scenario(case))
    with s.tx() as tx:
        extra = tx.execute("""INSERT INTO actors(org_id,kind,slug,display_name)
            VALUES (%s,'org_agent','testbackup','另一位测试') RETURNING id""", (s.org,)).fetchone()["id"]
        seed_agent(tx, extra, "testing")
        tx.execute("UPDATE agent_configs SET tools=ARRAY['project_read'] WHERE actor_id=%s", (extra,))
        insert_assignments(tx,s.org,s.project,extra,{"testing"})
    from tests.goal_case import approval, create
    from worklore.goals.contracts import WriteRequest

    goal_path = create(s)
    data = approval(s)
    data["agents"] = [str(a.id) for a in s.actors.values() if a.kind == "org_agent"] + [str(extra)]
    assert s.post(goal_path+"/confirm",**data).status_code == 303
    base = s.one("SELECT id,source_ids FROM baselines")
    s.baseline_id = base["id"]
    from worklore.goals.scope import load_goal
    with s.tx() as tx:
        s.goal=load_goal(tx,s.owner,s.baseline_id)
    s.answers["goal_plan"] = {"steps":[
        {"operation":op,"key":key,"purpose":key,"reason":"角色可用","source_ids":list(map(str,base["source_ids"])),
         "requires":deps,"executor_id":str(s.actors[who].id),"responsible_id":str(s.owner.id),"check_ids":[1]}
        for key,op,deps,who in (("inspect_ui","investigate",[],"engineering"),
                                ("summary","synthesize",["inspect_ui"],"coordinator"),
                                ("check","challenge",["summary"],"testing"))]}
    s.plan_id=planner.propose(s.tx,s,WriteRequest(s.owner,uuid4(),3,preview(s)),s.baseline_id)
    from worklore.identity.accounts import Actor
    s.actors["backup"] = Actor(extra, s.org, "org_agent", None)
    if origin == "check":
        configure_work(s)
        assert worker.run_once(s.tx, s)
        assert worker.run_once(s.tx, s)
    qid, _waiter, gap=ask(s,key=origin,target="backup")
    lease=reply_task(s)
    with s.tx() as tx:
        reply=questions.Reply(conclusion="依据明确",refs=gap.refs,unresolved=[],
                              spans=[{"id":gap.refs[0],"first":1,"last":1}])
        assert questions.answer(tx,lease,qid,reply)=="resolved"
    task=node(s,"check")
    result=s.post(f"{goal_path}/steps/{task['id']}/control", action="reassign",reason="转交",
                  version=task["version"],executor_id=str(extra),preview=preview(s))
    assert result.status_code==403


def test_derived_output_rechecks_peer_grant(case):
    s=planned(case)
    qid, _waiter, gap=ask(s)
    lease=reply_task(s)
    with s.tx() as tx:
        reply=questions.Reply(conclusion="依据明确",refs=gap.refs,unresolved=[],
                              spans=[{"id":gap.refs[0],"first":1,"last":1}])
        assert questions.answer(tx,lease,qid,reply)=="resolved"
    key=node(s,"check")["id"]
    with s.tx() as tx:
        dispatch.require_provenance(tx,key)
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s",(s.agent.id,))
        with pytest.raises(HTTPException):
            dispatch.require_provenance(tx,key)


def test_idle_plan_can_activate_once(case):
    from worklore.goals import plan
    s=confirmed(case)
    log=s.one("SELECT id FROM model_calls ORDER BY created_at DESC LIMIT 1")["id"]
    with s.tx() as tx:
        key=plan.store(tx,s.goal,s.steps,log,"已存入的计划")
    for _ in range(2):
        assert planner.propose(s.tx,s,s.plan_write,s.baseline_id)==key
    assert s.one("SELECT count(*) n FROM tasks WHERE kind='goal_step'")["n"]==4


def test_replan_sibling_blocks_verified_label(case):
    s=configure_work(planned(case))
    for _ in range(4):
        assert worker.run_once(s.tx,s)
    assert "影响分析已独立核对" in s.get(s.goal_path).text
    task=node(s,"inspect_query")
    with s.tx() as tx:
        replan.enqueue(tx,task["id"],"变更甲")
        replan.enqueue(tx,task["id"],"变更乙")
    s.answers["goal_replan"]=lambda c:{"steps":c.inputs["steps"],"reason":"补查变更","check_ids":[1],"estimated_calls":3}
    for _ in range(5):
        worker.run_once(s.tx,s)
    assert s.one("SELECT 1 FROM goal_triggers WHERE state='blocked'")
    assert "影响分析已独立核对" not in s.get(s.goal_path).text


def test_reject_unseen_and_unapproved_executor_result(case):
    s=planned(case)
    s.answers["goal_investigate"]=lambda call: finding(call)|{"refs":[str(uuid4())]}
    assert worker.run_once(s.tx,s)
    assert not s.one("SELECT 1 FROM goal_findings")
    assert s.one("SELECT count(*) n FROM model_calls WHERE role='goal_investigate'")["n"]==2
    assert s.one("SELECT used,reserved FROM goal_usage")=={"used":5,"reserved":0}
    assert s.one("SELECT 1 FROM tasks WHERE kind='goal_step' AND state='blocked'")


def test_correction_explicitly_scopes_evidence_and_checks(case):
    s=planned(case)
    def correct(call):
        if not call.inputs["correction"]:
            return finding(call) | {"refs":[str(s.baseline_id)]}
        return finding(call) | {"refs":call.inputs["allowed_refs"][:1],
                                "check_ids":call.inputs["expected_check_ids"]}
    s.answers["goal_investigate"]=correct
    assert worker.run_once(s.tx,s)
    assert s.one("SELECT count(*) n FROM goal_findings")["n"]==1
    assert s.one("SELECT used,reserved FROM goal_usage")=={"used":5,"reserved":0}


def test_active_timeout_does_not_reissue_unreconciled_call(case):
    s=configure_work(planned(case))
    task=node(s,"inspect_ui")
    from tests.test_goal_dispatch import take
    from worklore.goals import execution

    with s.tx() as tx:
        lease=take(tx,s,"inspect_ui")
        assert execution._prepare(tx,lease,0,uuid4())
        tx.execute("UPDATE tasks SET lease_expires_at=clock_timestamp() WHERE id=%s",(lease.task_id,))
        offer=tx.execute("SELECT id FROM handoffs WHERE task_id=%s",(lease.task_id,)).fetchone()
        new=handoff.claim(tx,offer["id"],s.actors["engineering"])
    execution.execute(s.tx,s,new)
    assert len(s.calls)==3
    assert s.one("SELECT state FROM tasks WHERE id=%s",(task["id"],))["state"]=="blocked"
    assert s.one("SELECT reserved FROM goal_usage")["reserved"]==1


def test_model_repair_names_invalid_gap_field_without_echoing_body(case):
    s=planned(case)
    def correct(call):
        if call.inputs["correction"]:
            return finding(call)
        return finding(call) | {"verdict": "needs_evidence", "gaps":[{
            "check_id":1, "fact":"scope", "question":"范围", "impact":"取数",
            "candidates":[], "refs":[], "share_ref":"INVALID_CANARY"}]}
    s.answers["goal_investigate"]=correct
    assert worker.run_once(s.tx,s)
    message=s.calls[-1].inputs["correction"]
    assert "share_ref" in str(message) and "INVALID_CANARY" not in str(message)
    assert s.one("SELECT count(*) n FROM goal_findings")["n"]==1


def test_human_clarification_follows_dependent_summary_not_sibling(case):
    from worklore.goals import decisions
    from worklore.goals.contracts import WriteRequest
    s = configure_work(planned(case))
    qid, _, _ = ask(s, target=None)
    version = s.one("SELECT version FROM goal_questions WHERE id=%s", (qid,))["version"]
    write = WriteRequest(s.owner, uuid4(), version, preview(s))
    with s.tx() as tx:
        decisions.resolve(tx, write, qid, "clarify", "仍需核实下游接口，报告只描述现状")
    for _ in range(4):
        assert worker.run_once(s.tx, s)
    individual = {call.inputs["key"]: call.inputs for call in s.calls if call.role == "goal_investigate"}
    assert not individual["inspect_query"]["answers"]
    for call in s.calls:
        if call.role in ("goal_synthesize", "goal_challenge"):
            assert any(a["kind"] == "decision" and "核实下游接口" in a["conclusion"]
                       for a in call.inputs["answers"])
    assert node(s, "check")["state"] == "done"


def test_peer_job_without_budget_goes_to_human(case):
    s = configure_work(planned(case))
    qid, waiter, _ = ask(s)
    with s.tx() as tx:
        tx.execute("UPDATE goal_usage SET used=model_limit")
    for _ in range(3):
        worker.run_once(s.tx, s)
    assert s.one("SELECT status FROM goal_questions WHERE id=%s", (qid,))["status"] == "needs_human"
    assert s.one("SELECT state FROM tasks WHERE id=%s", (waiter.task_id,))["state"] == "waiting"
    assert "澄清目标依据" in s.get("/inbox").text


def test_approved_project_stays_manageable_when_coordinator_disabled(case):
    from worklore.tasks.control import invalidate_access
    s = planned(case)
    with s.tx() as tx:
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (s.agent.id,))
        invalidate_access(tx, s.org)
    page = s.get(s.goal_path)
    assert page.status_code == 200 and "管理任务" in page.text
    assert s.get(s.goal_path,"guest").status_code == 404
    with s.tx() as tx:
        tx.execute("UPDATE project_shares SET source_version=source_version+1")
    assert s.get(s.goal_path).status_code == 404


def test_pending_inaccessible_revision_does_not_hide_current_plan(case):
    from tests.goal_case import fields
    from worklore.tasks.control import invalidate_access

    s = planned(case)
    ask(s, target=None)
    original = s.answers["goal_analyze"]
    s.answers["goal_analyze"] = lambda c: original(c) | {"goal": "STALE-DRAFT-TITLE"}
    assert s.post(s.goal_path + "/revise", version=s.plan_write.expected_version,
                  **fields(s, text="STALE-DRAFT-INSTRUCTION")).status_code == 303
    with s.tx() as tx:
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (s.agent.id,))
        invalidate_access(tx, s.org)
    page = s.get(s.goal_path)
    assert page.status_code == 200 and "管理任务" in page.text
    assert "STALE-DRAFT" not in page.text and "STALE-DRAFT" not in s.get(s.start).text
    assert "STALE-DRAFT" not in s.get("/inbox").text
    assert "确认目标</button>" not in page.text
