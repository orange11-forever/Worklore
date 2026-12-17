from uuid import uuid4

from tests.goal_case import approval, fields, planned, preview
from tests.test_goal_dispatch import configure_work, node
from worklore import worker


def test_concurrent_control_rechecks_inputs(case):
    s = configure_work(planned(case))
    summary = node(s, "summary")
    path = s.goal_path + f"/steps/{summary['id']}/control"
    data = {"action": "pause", "reason": "核实时间", "preview": preview(s)}
    assert s.post(path, version=summary["version"], **data).status_code == 303
    assert worker.run_once(s.tx, s)
    assert worker.run_once(s.tx, s)
    paused = node(s, "summary")
    assert paused["state"] == "paused"
    assert s.post(path, version=summary["version"], **data).status_code == 409
    data["action"] = "resume"
    assert s.post(path, version=paused["version"], **data).status_code == 303
    assert node(s, "summary")["state"] == "ready"
    assert s.post(path, version=node(s, "summary")["version"],
                  **(data | {"action": "cancel"})).status_code == 303
    assert node(s, "summary")["state"] == "cancelled"
    assert not worker.run_once(s.tx, s)


def test_reconfirm_cancels_old_jobs(case):
    s = planned(case)
    old = s.plan_id
    assert s.post(s.goal_path + "/revise", version=s.plan_write.expected_version,
                  **fields(s,text="新基线")).status_code == 303
    assert s.post(s.goal_path + "/confirm", **approval(s)).status_code == 303
    assert not s.one("SELECT 1 FROM goal_plans WHERE id=%s AND is_current", (old,))
    assert not s.one("SELECT 1 FROM tasks WHERE baseline_id=%s AND state<>'cancelled'", (s.baseline_id,))
    assert not worker.run_once(s.tx, s)


def test_project_questions_use_current_history_only(case):
    s = configure_work(planned(case))
    assert worker.run_once(s.tx, s)
    def answer(call):
        return {"claims": [{"event_id": call.inputs["events"][0]["event_id"], "text": "已完成一次调查"}]}

    s.answers["goal_history"] = answer
    path = s.goal_path + "/ask"
    data = {"version": s.plan_write.expected_version, "preview": preview(s), "question": "现在谁在做？",
            "command_id": str(uuid4())}
    result = s.post(path, **data)
    assert result.status_code == 200 and "已完成一次调查" in result.text
    assert "#event-" in result.text
    assert s.post(path, **data).status_code == 200
    assert sum(c.role == "goal_history" for c in s.calls) == 1
    assert s.one("SELECT count(*) n FROM tasks WHERE kind='goal_step'")["n"] == 4
    s.answers["goal_history"] = {"claims": [{"event_id": str(uuid4()), "text": "全部做完"}]}
    assert s.post(path, **(data | {"command_id": str(uuid4())})).status_code == 409
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": 7,"reserved":0}


def test_new_evidence_requires_valid_scope_and_owner(case):
    s = planned(case)
    task = node(s,"inspect_query")
    path = s.goal_path + f"/steps/{task['id']}/evidence"
    args = {"source_id": str(s.goal.refs[0].id), "reason":"补充分页情况",
            "version":task["version"], "preview":preview(s), "command_id":str(uuid4())}
    assert s.post(path,"chen",**args).status_code == 403
    assert s.post(path,**(args | {"source_id": str(uuid4())})).status_code in (404,422)
    assert s.post(path,**args).status_code == s.post(path,**args).status_code == 303
    assert s.one("SELECT count(*) n FROM goal_triggers")["n"] == 1
    assert s.one("SELECT count(*) n FROM goal_executions WHERE operation='replan'")["n"] == 1
