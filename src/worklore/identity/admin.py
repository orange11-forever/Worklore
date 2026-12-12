import json
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.commands import command_conflict, command_lock
from worklore.identity.session import Session, find_session_by_id


def apply_admin_command(
    tx: Tx,
    session: Session,
    *,
    target_id: UUID,
    command_id: UUID,
    expected_version: int,
    tool_call_limit: int | None = None,
) -> None:
    current = find_session_by_id(tx, session.session_id, lock=True)
    if current is None or current.account_id != session.account_id or not current.is_admin:
        raise HTTPException(403, "需要组织管理员权限")
    if current.actor != session.actor or current.context_version != session.context_version:
        raise HTTPException(409, "工作空间已切换，请刷新后重试")

    actor = current.actor
    action = "disable_agent" if tool_call_limit is None else "set_project_limit"
    payload = json.dumps([action, str(target_id), expected_version, tool_call_limit])
    digest = sha256(payload.encode("ascii")).hexdigest()
    command_lock(tx, actor.org_id, command_id)
    if tx.execute("SELECT 1 FROM command_receipts WHERE org_id = %s AND command_id = %s",
                  (actor.org_id, command_id)).fetchone():
        raise command_conflict()
    receipt = tx.execute(
        """
        SELECT actor_id, input_digest FROM identity_commands
        WHERE org_id = %s AND command_id = %s
        """,
        (actor.org_id, command_id),
    ).fetchone()
    if receipt:
        if receipt["actor_id"] != actor.id or receipt["input_digest"] != digest:
            raise command_conflict()
        return

    if action == "disable_agent":
        result = tx.execute(
            """
            UPDATE actors SET enabled = false, version = version + 1
            WHERE id = %s AND org_id = %s AND kind = 'org_agent' AND version = %s
            RETURNING version
            """,
            (target_id, actor.org_id, expected_version),
        ).fetchone()
        lookup = "SELECT 1 FROM actors WHERE id = %s AND org_id = %s AND kind = 'org_agent'"
    else:
        result = tx.execute(
            """
            UPDATE projects SET tool_call_limit = %s, version = version + 1
            WHERE id = %s AND org_id = %s AND version = %s RETURNING version
            """,
            (tool_call_limit, target_id, actor.org_id, expected_version),
        ).fetchone()
        lookup = "SELECT 1 FROM projects WHERE id = %s AND org_id = %s"

    if result is None:
        if tx.execute(lookup, (target_id, actor.org_id)).fetchone() is None:
            raise HTTPException(404, "指定对象不可用")
        raise HTTPException(409, "设置已更新，请刷新后重试")

    tx.execute(
        """
        INSERT INTO identity_commands
            (org_id, command_id, actor_id, action, target_id, input_digest, result_version,
             authorization_role, authorization_actor_version, authorization_membership_version)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (actor.org_id, command_id, actor.id, action, target_id, digest, result["version"],
         current.role, current.actor_version, current.membership_version),
    )
