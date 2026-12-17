from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from tests.goal_case import planned
from tests.test_goal_dispatch import configure_work, finding, node, take
from worklore import worker
from worklore.goals.service import reserve_model
from worklore.tasks import control, handoff


def test_last_slot_and_revoke(case):
    s = configure_work(planned(case))
    with s.tx() as tx:
        tx.execute("UPDATE goal_usage SET used=47")
    barrier = Barrier(2)

    def reserve(_):
        with s.tx() as tx:
            barrier.wait(timeout=15)
            return reserve_model(tx, s.brief, uuid4())

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(reserve, range(2))) == 1
    assert worker.run_once(s.tx, s)
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": 47, "reserved": 1}
    assert len(s.calls) == 3
    assert s.one("SELECT 1 FROM tasks WHERE state='paused' AND kind='goal_step'")


def test_stale_executor_cannot_publish(case):
    from worklore.goals.execution import Finding, submit
    s = planned(case)
    with s.tx() as tx:
        lease = take(tx, s, "inspect_ui")
        control.control(tx, s.owner, lease.task_id, "pause", "暂停核对")
    with s.tx() as tx:
        result = Finding(summary="旧结论", refs=[s.goal.refs[0].id], check_ids=[1], gaps=[], verdict="observed")
        assert not submit(tx, lease, result)
    assert not s.one("SELECT 1 FROM goal_findings")
    assert node(s, "inspect_ui")["state"] == "paused"
    assert s.one("SELECT 1 FROM late_results WHERE task_id=%s", (lease.task_id,))


def test_revoke_while_model_runs(case):
    s = planned(case)

    def revoke(call):
        with s.tx() as tx:
            tx.execute("UPDATE actors SET enabled=false WHERE id=(SELECT executor_id FROM tasks WHERE state='running')")
            control.invalidate_access(tx, s.org)
        return finding(call)

    s.answers["goal_investigate"] = revoke
    assert worker.run_once(s.tx, s)
    assert not s.one("SELECT 1 FROM goal_findings")
    assert s.one("SELECT 1 FROM late_results")
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": 4, "reserved": 0}


def test_expired_lease_rejects_old_input(case):
    s = planned(case)
    with s.tx() as tx:
        old = take(tx, s, "inspect_ui")
        tx.execute("UPDATE tasks SET lease_expires_at=clock_timestamp() WHERE id=%s", (old.task_id,))
        job = tx.execute("SELECT id FROM handoffs WHERE task_id=%s AND closed_at IS NULL",
                         (old.task_id,)).fetchone()
        new = handoff.claim(tx, job["id"], s.actors["engineering"])
        assert new and new.epoch > old.epoch
        assert not handoff.complete(tx, old, uuid4())
        assert handoff.current(tx, new)
