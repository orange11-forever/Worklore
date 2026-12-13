from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.workflow import Scenario


@pytest.fixture
def running(case):
    from worklore.tasks.handoff import claim, offer

    flow = Scenario(case)
    flow.baseline()
    flow.plan()
    flow.task = flow.one("SELECT id FROM tasks WHERE kind='implement'")["id"]
    flow.dev = flow.actors["engineering"]
    with flow.tx() as tx:
        flow.lease = claim(tx, offer(tx, flow.task, flow.dev.id, []).id, flow.dev)
    return flow


def test_last_tool_slot(running):
    from worklore.agents.runtime import reserve_call

    with running.tx() as tx:
        tx.execute("UPDATE tasks SET tools_used=19 WHERE id=%s", (running.task,))
    barrier = Barrier(2)

    def reserve(_):
        with running.tx() as tx:
            barrier.wait(timeout=10)
            return reserve_call(tx, running.lease, "project_read") is not None

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(reserve, range(2))) == 1
    assert running.one("SELECT tools_used FROM tasks WHERE id=%s", (running.task,))["tools_used"] == 20
    from worklore.tasks.handoff import complete, renew
    with running.tx() as tx:
        assert renew(tx, running.lease)
        assert not reserve_call(tx, running.lease, "project_read")
        assert complete(tx, running.lease, uuid4())


def test_reassign_while_paused_does_not_auto_resume(running):
    from worklore.tasks.control import control, reassign
    from worklore.tasks.handoff import complete

    with running.tx() as tx:
        control(tx, running.owner, running.task, "pause", "自动修复已达上限")
        assert reassign(tx, running.owner, running.task, running.dev.id, running.owner.id, "交接") == "paused"
        assert not complete(tx, running.lease, uuid4())
        assert control(tx, running.owner, running.task, "resume", "继续") == "ready"


def test_resume_preparation_uses_current_coordinator(running):
    from worklore.agents.runtime import preparation
    from worklore.tasks.control import control

    with running.tx() as tx:
        coordinator = running.actors["coordinator"]
        lease = preparation(tx, coordinator, running.project, "baseline", running.brief, running.owner.id)
        control(tx, running.owner, lease.task_id, "pause", "等待授权")
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (coordinator.id,))
        tx.execute("UPDATE agent_configs SET capabilities=array_append(capabilities,'coordinator') WHERE actor_id=%s",
                   (running.dev.id,))
        tx.execute("""INSERT INTO project_role_assignments(org_id,project_id,actor_id,role)
                      VALUES (%s,%s,%s,'coordinator')""", (running.org,running.project,running.dev.id))
        assert control(tx, running.owner, lease.task_id, "resume", "已指定协调者") == "ready"
        assert tx.execute("SELECT executor_id FROM tasks WHERE id=%s", (lease.task_id,)).fetchone()["executor_id"] == running.dev.id


def test_last_permitted_tool_can_complete_and_replay_does_not_spend(running):
    from worklore.agents.runtime import reserve_call
    from worklore.tasks.handoff import complete

    command = uuid4()
    with running.tx() as tx:
        tx.execute("UPDATE tasks SET tools_used=19 WHERE id=%s", (running.task,))
        assert reserve_call(tx, running.lease, "model")
        assert reserve_call(tx, running.lease, "project_read", command_id=command)
    with running.tx() as tx:
        assert reserve_call(tx, running.lease, "project_read", command_id=command) is None
        assert complete(tx, running.lease, uuid4())
    assert running.one("SELECT tools_used FROM tasks WHERE id=%s", (running.task,))["tools_used"] == 20


def test_deadline(running):
    from worklore.agents.runtime import reserve_call
    from worklore.tasks.handoff import renew

    started = running.one("SELECT started_at FROM tasks WHERE id=%s", (running.task,))["started_at"]
    with running.tx() as tx:
        assert renew(tx, running.lease)
        assert reserve_call(tx, running.lease, "model", started + timedelta(seconds=600)) is None
    assert running.one("SELECT state FROM tasks WHERE id=%s", (running.task,))["state"] == "paused"


def test_pause_resume_cancel_fences_old_lease(running):
    from worklore.agents.runtime import reserve_call
    from worklore.tasks.control import control
    from worklore.tasks.handoff import claim, complete, offer

    with running.tx() as tx:
        assert reserve_call(tx, running.lease, "project_read")
        assert control(tx, running.owner, running.task, "pause", "复查") == "paused"
        assert not reserve_call(tx, running.lease, "model")
        assert control(tx, running.owner, running.task, "resume", "复查完毕") == "ready"
        lease = claim(tx, offer(tx, running.task, running.dev.id, []).id, running.dev)
        assert not complete(tx, running.lease, uuid4())
        assert control(tx, running.owner, running.task, "cancel", "不再需要") == "cancelled"
        with pytest.raises(HTTPException):
            control(tx, running.owner, running.task, "resume", "不应允许")
        assert not reserve_call(tx, lease, "model")
        assert not complete(tx, lease, uuid4())
    assert running.one("SELECT state,tools_used FROM tasks WHERE id=%s", (running.task,)) == {
        "state": "cancelled", "tools_used": 1,
    }


@pytest.mark.parametrize("change", ["member", "tools", "baseline"])
def test_authority_rechecked_before_call_and_return(running, change):
    from worklore.agents.runtime import reserve_call
    from worklore.tasks.control import invalidate_access
    from worklore.tasks.handoff import complete

    with running.tx() as tx:
        if change == "member":
            tx.execute("DELETE FROM project_members WHERE actor_id=%s", (running.peer.id,))
            invalidate_access(tx, running.org)
            assert tx.execute("SELECT state FROM tasks WHERE id=%s", (running.task,)).fetchone()["state"] == "reassign"
        elif change == "tools":
            tx.execute("UPDATE agent_configs SET tools='{}' WHERE actor_id=%s", (running.dev.id,))
        else:
            tx.execute("UPDATE briefs SET baseline_version=2 WHERE id=%s", (running.brief,))
        assert not reserve_call(tx, running.lease, "model")
        assert not complete(tx, running.lease, uuid4())
    row = running.one("SELECT state,output_id,tools_used FROM tasks WHERE id=%s", (running.task,))
    assert row["state"] in ("paused", "reassign") and row["output_id"] is None and row["tools_used"] == 0


def test_resume_and_reassign_preserve_waiting(running):
    from worklore.tasks.control import control, reassign

    task = running.one("SELECT * FROM tasks WHERE kind='verify'")
    with running.tx() as tx:
        control(tx, running.owner, task["id"], "pause", "待复查")
        assert control(tx, running.owner, task["id"], "resume", "已复查") == "waiting"
        with pytest.raises(HTTPException):
            reassign(tx, running.owner, task["id"], running.dev.id, running.peer.id, "不能自验")
        reassign(tx, running.owner, task["id"], task["executor_id"], running.owner.id, "变更责任人")
    assert running.one("SELECT state FROM tasks WHERE kind='verify'")["state"] == "waiting"


def test_budget_requires_owner_and_respects_project_ceiling(running):
    from worklore.agents.runtime import reserve_call
    from worklore.tasks.control import set_budget

    with running.tx() as tx:
        tx.execute("UPDATE projects SET tool_call_limit=5 WHERE id=%s", (running.project,))
        with pytest.raises(HTTPException):
            set_budget(tx, running.peer, running.task, 4, "技术负责人不能提额")
        with pytest.raises(HTTPException):
            set_budget(tx, running.owner, running.task, 6, "超出上限")
        assert set_budget(tx, running.owner, running.task, 1, "一次") == 1
        assert not reserve_call(tx, running.lease, "run_checks")
        assert reserve_call(tx, running.lease, "project_read")
        assert not reserve_call(tx, running.lease, "propose_change")
    assert running.one("SELECT state,tools_used FROM tasks WHERE id=%s", (running.task,)) == {
        "state": "paused", "tools_used": 1,
    }


def test_personal_retries_accumulate_without_project_events(case):
    from worklore.agents.runtime import fail, preparation, reserve_call
    from worklore.tasks.handoff import complete

    flow = Scenario(case)
    assistant = flow.actors["lin-assistant"]
    with flow.tx() as tx:
        draft = tx.execute(
            """INSERT INTO private_drafts (org_id,owner_id,goal,checks,technical_agreement,private_note)
               VALUES (%s,%s,'私有','','','') RETURNING id""", (flow.org, flow.owner.id),
        ).fetchone()["id"]
        tx.execute(
            """INSERT INTO private_grants (org_id, owner_id, draft_id, assistant_id, project_id, action, purpose,
                   tool, fields, decision, call_limit, expires_at) VALUES
               (%s,%s,%s,%s,%s,'draft.read','prepare_brief','personal_model','{goal}','allow',3,now()+interval '1 day')""",
            (flow.org, flow.owner.id, draft, assistant.id, flow.project),
        )
        args = (assistant, flow.project, "personal", draft, flow.owner.id)
        first = preparation(tx, *args)
        assert preparation(tx, *args) is None
        assert reserve_call(tx, first, "personal_model")
        fail(tx, first, "invalid_response")
    with flow.tx() as tx:
        retry = preparation(tx, *args)
        assert first.task_id == retry.task_id and first.epoch < retry.epoch
        assert reserve_call(tx, retry, "personal_model")
        assert complete(tx, retry, uuid4())
    assert flow.one("SELECT tools_used FROM tasks WHERE kind='personal'")["tools_used"] == 2
    assert not flow.one("SELECT * FROM task_events")


def test_renewed_grant_recovers_only_automatic_pause(case):
    from tests.test_personal import PersonalCase
    from worklore.agents.runtime import preparation, reserve_call
    from worklore.identity.accounts import Actor
    from worklore.tasks.control import control, invalidate_access
    from worklore.tasks.handoff import complete

    personal = PersonalCase(case)
    grant = personal.grant()
    with personal.state.transaction() as tx:
        row = tx.execute("SELECT * FROM private_grants WHERE id=%s", (grant,)).fetchone()
        actor = Actor(row["assistant_id"], row["org_id"], "personal", row["owner_id"])
        owner = Actor(row["owner_id"], row["org_id"], "human", None)
        args = (actor, personal.project, "personal", row["draft_id"], owner.id)
        lease = preparation(tx, *args)
        assert reserve_call(tx, lease, "personal_model")
        tx.execute("UPDATE private_grants SET revoked_at=clock_timestamp() WHERE id=%s", (grant,))
        invalidate_access(tx, actor.org_id)
        assert not complete(tx, lease, uuid4())
    with personal.state.transaction() as tx:
        tx.execute(
            """INSERT INTO private_grants (org_id,owner_id,draft_id,assistant_id,project_id,action,purpose,
                       tool,fields,decision,call_limit,expires_at)
               SELECT org_id,owner_id,draft_id,assistant_id,project_id,action,purpose,tool,fields,decision,
                      call_limit,expires_at FROM private_grants WHERE id=%s""", (grant,),
        )
        next_lease = preparation(tx, *args)
        assert next_lease and next_lease.task_id == lease.task_id and next_lease.epoch > lease.epoch
        assert not complete(tx, lease, uuid4())
        assert control(tx, owner, lease.task_id, "pause", "手动暂停") == "paused"
        assert preparation(tx, *args) is None
