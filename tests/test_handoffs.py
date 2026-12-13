from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.workflow import Scenario


@pytest.fixture
def flow(case):
    scenario = Scenario(case)
    scenario.baseline()
    scenario.plan()
    scenario.task = scenario.one("SELECT id FROM tasks WHERE kind='implement'")["id"]
    scenario.dev = scenario.actors["engineering"]
    return scenario


def test_one_claim_wins(flow):
    from worklore.tasks.handoff import claim, offer

    with flow.tx() as tx:
        job = offer(tx, flow.task, flow.dev.id, [])
        assert offer(tx, flow.task, flow.dev.id, []).id == job.id
    barrier = Barrier(2)

    def receive(_):
        with flow.tx() as tx:
            barrier.wait(timeout=10)
            return claim(tx, job.id, flow.dev) is not None

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(receive, range(2))) == 1
    assert flow.one("SELECT count(*) AS n FROM task_runs WHERE task_id=%s", (flow.task,))["n"] == 1


def test_expired_worker_late_result(flow):
    from worklore.tasks.handoff import claim, complete, offer, renew

    old, new = uuid4(), uuid4()
    with flow.tx() as tx:
        job = offer(tx, flow.task, flow.dev.id, [])
        first = claim(tx, job.id, flow.dev)
        tx.execute("UPDATE tasks SET lease_expires_at=clock_timestamp() WHERE id=%s", (flow.task,))
    with flow.tx() as tx:
        assert not renew(tx, first)
        second = claim(tx, job.id, flow.dev)
        assert second.epoch > first.epoch and second.attempt > first.attempt
        assert complete(tx, second, new)
    with flow.tx() as tx:
        assert not complete(tx, first, old)
        assert not complete(tx, first, old)
        assert not claim(tx, job.id, flow.dev)
    assert flow.one("SELECT output_id FROM tasks WHERE id=%s", (flow.task,))["output_id"] == new
    assert flow.one("SELECT array_agg(output_id) ids FROM late_results")["ids"] == [old]


def test_rejection_requires_target_and_reason(flow):
    from worklore.tasks.handoff import claim, offer, reject

    with flow.tx() as tx:
        job = offer(tx, flow.task, flow.dev.id, [])
        assert not claim(tx, job.id, flow.actors["testing"])
        with pytest.raises(HTTPException):
            reject(tx, job.id, flow.dev, "  ")
        assert reject(tx, job.id, flow.dev, "缺少配置")
        assert not claim(tx, job.id, flow.dev)
    assert flow.one("SELECT state,reason FROM tasks WHERE id=%s", (flow.task,)) == {
        "state": "reassign", "reason": "缺少配置",
    }


def test_disabled_recipient_cannot_claim(flow):
    from worklore.tasks.handoff import claim, offer

    with flow.tx() as tx:
        job = offer(tx, flow.task, flow.dev.id, [])
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (flow.dev.id,))
        assert claim(tx, job.id, flow.dev) is None
    assert flow.one("SELECT state FROM tasks WHERE id=%s", (flow.task,))["state"] == "reassign"


def test_timeout_notifies_coordinator_then_owner(flow):
    from worklore.tasks.handoff import claim, offer

    with flow.tx() as tx:
        job = offer(tx, flow.task, flow.dev.id, [])
        tx.execute("UPDATE handoffs SET expires_at=clock_timestamp() WHERE id=%s", (job.id,))
        assert claim(tx, job.id, flow.dev) is None
        assert claim(tx, job.id, flow.dev) is None
    with flow.tx() as tx:
        recipients = tx.execute(
            """SELECT recipient_id FROM task_events WHERE task_id=%s AND event IN ('handoff_timeout','reassign')
               ORDER BY created_at""", (flow.task,),
        ).fetchall()
    assert [r["recipient_id"] for r in recipients] == [flow.actors["coordinator"].id, flow.owner.id]


def test_direct_handoff_does_not_depend_on_coordinator(flow):
    from worklore.tasks.handoff import claim, complete, offer

    with flow.tx() as tx:
        tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (flow.actors["coordinator"].id,))
        tester = flow.actors["testing"]
        suite = tx.execute("SELECT id FROM tasks WHERE kind='prepare_checks'").fetchone()["id"]
        lease = claim(tx, offer(tx, suite, tester.id, []).id, tester)
        output = uuid4()
        assert complete(tx, lease, output)
        job = offer(tx, flow.task, flow.dev.id, [output], sender_id=tester.id)
        assert claim(tx, job.id, flow.dev)
    assert flow.one("SELECT sender_id, inputs FROM handoffs WHERE id=%s", (job.id,)) == {
        "sender_id": tester.id, "inputs": [output],
    }


def test_timeout_offers_eligible_alternative(flow):
    from worklore.tasks.handoff import claim, offer

    with flow.tx() as tx:
        alt = tx.execute(
            """INSERT INTO actors(org_id,slug,kind,display_name)
               VALUES (%s,'backup','org_agent','备选研发') RETURNING id""", (flow.org,)
        ).fetchone()["id"]
        tx.execute("""INSERT INTO agent_configs(org_id,actor_id,capabilities,tools)
                      VALUES (%s,%s,'{engineering}','{project_read,propose_change}')""", (flow.org,alt))
        tx.execute("INSERT INTO project_members(org_id,project_id,actor_id) VALUES (%s,%s,%s)",
                   (flow.org,flow.project,alt))
        tx.execute("""INSERT INTO project_role_assignments(org_id,project_id,actor_id,role)
                      VALUES (%s,%s,%s,'engineering')""", (flow.org,flow.project,alt))
        handoff = offer(tx,flow.task,flow.dev.id,[])
        tx.execute("UPDATE handoffs SET expires_at=now() WHERE id=%s", (handoff.id,))
        assert not claim(tx,handoff.id,flow.dev)
        assert tx.execute("SELECT target_id FROM handoffs WHERE closed_at IS NULL").fetchone()["target_id"] == alt


def test_worker_recovers_committed_claim_after_crash(flow):
    from worklore import worker
    from worklore.tasks.handoff import claim, complete, offer

    with flow.tx() as tx:
        tx.execute("UPDATE tasks SET state='paused' WHERE kind='prepare_checks'")
        claim(tx, offer(tx, flow.task, flow.dev.id, []).id, flow.dev)
        tx.execute("UPDATE tasks SET lease_expires_at=clock_timestamp() WHERE id=%s", (flow.task,))
    output = uuid4()

    def execute(transaction, model, lease):
        with transaction() as tx:
            assert complete(tx, lease, output)

    assert worker.run_once(flow.tx, flow, handler=execute)
    assert not worker.run_once(flow.tx, flow, handler=execute)
    row = flow.one("SELECT attempt,output_id FROM tasks WHERE id=%s", (flow.task,))
    assert row == {"attempt": 2, "output_id": output}


def test_dispatch_only_leaves_durable_offers(flow, monkeypatch):
    from worklore import worker

    monkeypatch.setattr(worker, "resolve_handler", lambda: None)
    assert worker.run_once(flow.tx, flow)
    assert worker.run_once(flow.tx, flow)
    assert not worker.run_once(flow.tx, flow)
    assert flow.one("SELECT count(*) n FROM handoffs WHERE closed_at IS NULL AND claimed_at IS NULL")["n"] == 2
    assert flow.one("SELECT count(*) n FROM task_runs r JOIN tasks t ON t.id=r.task_id WHERE t.baseline_id IS NOT NULL")["n"] == 0
