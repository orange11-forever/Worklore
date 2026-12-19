"""Dispatch durable offers and run at most one claimed task per iteration."""
import logging
import time
from threading import Event, Thread

from worklore.agents.ports import ModelPort
from worklore.agents.runtime import fail
from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.tasks.handoff import LEASE_TTL, WORKER_KINDS, Lease, claim, offer, renew

logger = logging.getLogger(__name__)


def resolve_handler():
    try:
        from worklore.verification.pipeline import execute
    except ModuleNotFoundError as exc:
        if exc.name not in {"worklore.verification", "worklore.verification.pipeline"}:
            raise
        return None
    return execute


def _next(tx: Tx, can_execute: bool, *, prefer_replan=False) -> tuple[bool, Lease | None]:
    # The organization lock precedes every task lock, just as it does in
    # membership management. Do not let a busy organization block the queue.
    task = tx.execute(
        """SELECT t.*,h.id AS handoff_id FROM tasks t JOIN organizations o ON o.id=t.org_id
           LEFT JOIN goal_executions e ON e.task_id=t.id
           LEFT JOIN handoffs h ON h.task_id=t.id AND h.closed_at IS NULL
           WHERE t.kind=ANY(%s) AND (
               t.state='ready'
               OR (t.state='offered' AND h.id IS NOT NULL AND (%s OR h.expires_at<=clock_timestamp()))
               OR (t.state='running' AND h.id IS NOT NULL AND t.lease_expires_at<=clock_timestamp()
                   AND (%s OR t.started_at+interval '10 minutes'<=clock_timestamp())))
           ORDER BY (coalesce(e.operation='replan',false)=%s) DESC, t.created_at, t.id
           LIMIT 1 FOR NO KEY UPDATE OF o SKIP LOCKED""",
        (list(WORKER_KINDS), can_execute, can_execute, prefer_replan),
    ).fetchone()
    if not task:
        return False, None
    handoff_id = task["handoff_id"]
    if task["state"] == "ready":
        if task["kind"] == "goal_step":
            from worklore.goals.dispatch import ready_inputs
            inputs = ready_inputs(tx, task["id"])
            if inputs is None:
                return True, None
        else:
            inputs = [task["baseline_id"]] + [row["output_id"] for row in tx.execute(
                """SELECT output_id FROM tasks WHERE baseline_id=%s AND kind=ANY(%s) AND state='done' ORDER BY kind""",
                (task["baseline_id"], task["depends_on"]),
            )]
        job = offer(tx, task["id"], task["executor_id"], inputs)
        if not job or not can_execute:
            return True, None
        handoff_id = job.id
    actor = Actor(task["executor_id"], task["org_id"], "org_agent", None)
    return True, claim(tx, handoff_id, actor)


def _heartbeat(transaction, lease: Lease, finished: Event) -> None:
    while not finished.wait(LEASE_TTL.total_seconds() / 3):
        with transaction() as tx:
            if not renew(tx, lease):
                return


def run_once(transaction, model: ModelPort, *, handler=None, prefer_replan=True) -> bool:
    """Commit the claim before execution. A crashed process leaves a reclaimable lease."""
    explicit = handler is not None
    handler = handler or resolve_handler()
    with transaction() as tx:
        picked, lease = _next(tx, handler is not None, prefer_replan=prefer_replan)
    if lease is None:
        if not picked and not explicit:
            from worklore.development import pipeline
            return pipeline.run_once(transaction,model)
        return picked
    if lease.kind == "goal_step" and not explicit:
        from worklore.goals.execution import execute
        handler = execute
    finished = Event()
    heartbeat = Thread(target=_heartbeat, args=(transaction, lease, finished), daemon=True)
    heartbeat.start()
    try:
        handler(transaction, model, lease)
    except Exception:
        with transaction() as tx:
            fail(tx, lease, "任务执行异常")
        if lease.kind == "goal_step" and not explicit:
            logger.error("只读任务执行异常，已停止本轮处理。任务编号 %s", lease.task_id)
            return True
        raise
    finally:
        finished.set()
        heartbeat.join()
    return True


def run(transaction, model: ModelPort, *, once: bool = False) -> None:
    handler = resolve_handler()
    if handler is None:
        logger.warning("未安装任务执行处理器，仅投递交接和处理超时，不领取新任务。")
    prefer_replan = True
    while True:
        picked = run_once(transaction, model, prefer_replan=prefer_replan)
        prefer_replan = not prefer_replan
        if once:
            return
        if not picked:
            time.sleep(1)
