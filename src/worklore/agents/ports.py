from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from psycopg.types.json import Jsonb

from worklore.db import Tx
from worklore.identity.accounts import Actor


@dataclass(frozen=True)
class ModelCall:
    org_id: UUID
    role: str
    goal: str
    input_refs: tuple[str, ...]
    inputs: dict = field(repr=False)
    output_schema: dict
    model_alias: str = "default"


@dataclass(frozen=True)
class ModelResult:
    call_id: str
    model: str
    output: dict = field(repr=False)
    elapsed_ms: int
    usage: dict[str, int] | None = None
    simulated: bool = False


class ModelError(Exception):
    def __init__(self, reason: str, *, result: ModelResult | None = None):
        self.reason = reason if reason in {"unavailable", "timeout", "invalid_response"} else "unavailable"
        self.result = result
        super().__init__(self.reason)


class ModelPort(Protocol):
    simulated: bool

    def complete(self, call: ModelCall) -> ModelResult: ...


def log_call(
    tx: Tx, actor: Actor, project_id: UUID, call: ModelCall, result: ModelResult | None, *,
    reason: str | None = None, task_id: UUID | None = None, simulated: bool = False,
) -> UUID:
    """Only reference identifiers and accounting data cross into the audit table."""
    if call.org_id != actor.org_id:
        raise ValueError("模型调用与执行者的组织不一致")
    if not result and not reason:
        raise ValueError("缺少模型结果或阻塞原因")
    return tx.execute(
        """INSERT INTO model_calls
               (org_id, project_id, actor_id, task_id, role, model_alias, input_refs, call_id, model,
                elapsed_ms, usage, simulated, status, reason)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING id""",
        (actor.org_id, project_id, actor.id, task_id, call.role, call.model_alias, list(call.input_refs),
         result.call_id if result else None, result.model if result else None, result.elapsed_ms if result else None,
         Jsonb(result.usage) if result and result.usage is not None else None,
         simulated or bool(result and result.simulated),
         "blocked" if reason else "completed", reason),
    ).fetchone()["id"]
