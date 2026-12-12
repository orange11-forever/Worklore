import json
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.db import Tx
from worklore.identity.session import Actor


def command_lock(tx: Tx, org_id: UUID, command_id: UUID) -> None:
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{org_id}/{command_id}",))


def command_conflict() -> HTTPException:
    return HTTPException(409, "此操作编号已被其他请求使用，请刷新后重试")


def expect_version(actual: int, expected: int) -> None:
    if actual != expected:
        raise HTTPException(409, "内容已更新，请刷新后重试")


@dataclass(frozen=True)
class Command:
    actor: Actor
    id: UUID
    action: str
    digest: str

    @classmethod
    def prepare(cls, actor: Actor, command_id: UUID, action: str, payload) -> "Command":
        encoded = json.dumps([action, payload], sort_keys=True, separators=(",", ":"), default=str).encode()
        return cls(actor, command_id, action, sha256(encoded).hexdigest())

    def receipt(self, tx: Tx) -> dict | None:
        command_lock(tx, self.actor.org_id, self.id)
        if tx.execute("SELECT 1 FROM identity_commands WHERE org_id = %s AND command_id = %s",
                      (self.actor.org_id, self.id)).fetchone():
            raise command_conflict()
        receipt = tx.execute(
            """SELECT actor_id, input_digest, result_id, result_version, authority FROM command_receipts
               WHERE org_id = %s AND command_id = %s""", (self.actor.org_id, self.id),
        ).fetchone()
        if receipt is None:
            return None
        if receipt["actor_id"] != self.actor.id or receipt["input_digest"] != self.digest:
            raise command_conflict()
        return receipt

    def replay(self, tx: Tx) -> UUID | None:
        receipt = self.receipt(tx)
        return receipt["result_id"] if receipt else None

    def record(self, tx: Tx, result_id: UUID, version: int, authority: dict) -> UUID:
        tx.execute(
            """INSERT INTO command_receipts
                   (org_id, command_id, actor_id, action, input_digest, result_id, result_version, authority)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (self.actor.org_id, self.id, self.actor.id, self.action, self.digest, result_id, version, Jsonb(authority)),
        )
        return result_id
