from dataclasses import dataclass
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from psycopg.errors import LockNotAvailable

from worklore.db import Tx
from worklore.identity.accounts import Actor, normalize_login
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import active_human
from worklore.identity.session import (
    SESSION_COOKIE,
    check_org_write,
    find_session,
    lock_organization,
)
from worklore.projects.access import handle_member_transition
from worklore.ui.context import build_shell
from worklore.ui.render import render

_ROLES = {"promote": "admin", "demote": "member", "transfer": "owner"}
_STATUSES = {"suspend": "suspended", "resume": "active", "remove": "removed", "leave": "removed"}
_DEPARTURES = {"leave", "remove"}
_REVOKE_ACCESS = _DEPARTURES | {"suspend"}
_PAGE_SIZE = 20


@dataclass(frozen=True)
class Membership:
    id: UUID
    org_id: UUID
    account_id: UUID
    actor_id: UUID
    role: str
    status: str
    version: int


def _permissions(operator_role: str, own: bool, role: str) -> tuple[str, ...]:
    if own:
        return ("leave",)
    if role == "owner":
        return ()
    if operator_role == "owner":
        return ("promote", "demote", "transfer", "suspend", "resume", "remove")
    if operator_role == "admin" and role == "member":
        return ("suspend", "resume", "remove")
    return ()


def _valid_actions(role: str, status: str) -> set[str]:
    if status == "suspended":
        return {"resume", "remove"}
    if status == "active":
        return {"promote" if role == "member" else "demote", "transfer", "suspend", "remove", "leave"}
    return set()


def _another_owner(tx: Tx, org_id: UUID, actor_id: UUID) -> bool:
    return bool(tx.execute(
        """SELECT 1 FROM org_memberships m JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           JOIN accounts c ON c.id = m.account_id
           WHERE m.org_id = %s AND m.actor_id <> %s AND m.role = 'owner' AND m.status = 'active'
             AND a.enabled AND c.enabled LIMIT 1 FOR SHARE OF c""",
        (org_id, actor_id),
    ).fetchone())


def _lock_members(tx: Tx, operator: Actor, member_id: UUID, action: str) -> tuple[Membership, Membership]:
    if action not in _ROLES and action not in _STATUSES:
        raise HTTPException(422, "未知成员操作")
    lock_organization(tx, operator.org_id)
    if operator.kind != "human":
        raise HTTPException(403, "当前组织身份不可用")
    human = active_human(tx, operator.org_id, operator.id)
    current = Membership(
        human["membership_id"], operator.org_id, human["account_id"], operator.id,
        human["role"], "active", human["version"],
    )

    # Match profile and workspace lock order: account, selected sessions, membership.
    identity = tx.execute(
        """SELECT m.actor_id FROM org_memberships m JOIN accounts c ON c.id = m.account_id
           WHERE m.org_id = %s AND m.id = %s FOR SHARE OF c""", (operator.org_id, member_id),
    ).fetchone()
    if not identity:
        raise HTTPException(404, "指定成员不可用")
    if current.role == "member" and current.id != member_id:
        raise HTTPException(403, "只能操作自己的成员身份")
    if action in _REVOKE_ACCESS:
        tx.execute(
            "SELECT token_hash FROM sessions WHERE actor_id = %s ORDER BY token_hash FOR UPDATE",
            (identity["actor_id"],),
        )
    target = tx.execute(
        """SELECT m.id, m.org_id, m.account_id, m.actor_id, m.role, m.status, m.version,
                  a.enabled AND c.enabled AS enabled
           FROM org_memberships m JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           JOIN accounts c ON c.id = m.account_id
           WHERE m.org_id = %s AND m.id = %s FOR NO KEY UPDATE OF m FOR SHARE OF a""",
        (operator.org_id, member_id),
    ).fetchone()
    if not target:
        raise HTTPException(404, "指定成员不可用")
    enabled = target.pop("enabled")
    if not enabled and (action in _ROLES or action == "resume"):
        raise HTTPException(409, "成员身份已停用，无法恢复或更改角色")
    return current, Membership(**target)


def _clear_sessions(tx: Tx, actor_id: UUID) -> None:
    # A login may have committed just before the membership lock. Include that
    # session too, but never wait behind a request already waiting for us.
    try:
        sessions = tx.execute(
            "SELECT token_hash FROM sessions WHERE actor_id = %s FOR UPDATE NOWAIT", (actor_id,),
        ).fetchall()
    except LockNotAvailable as exc:
        raise HTTPException(409, "成员会话正在切换，请刷新后重试") from exc
    with tx.cursor() as cursor:
        cursor.executemany(
            """UPDATE sessions SET actor_id = NULL, context_version = context_version + 1, csrf_token = %s
               WHERE token_hash = %s""",
            [(token_urlsafe(32), s["token_hash"]) for s in sessions],
        )


def _revoke(tx: Tx, operator: Membership, member: Membership, action: str) -> None:
    # Demotion ends invitation authority, while independent project grants stay valid.
    if action in _REVOKE_ACCESS:
        tx.execute(
            """UPDATE private_grants SET revoked_at = clock_timestamp(), version = version + 1
               WHERE org_id = %s AND owner_id = %s AND revoked_at IS NULL""",
            (member.org_id, member.actor_id),
        )
    tx.execute(
        """UPDATE invitations SET revoked_at = statement_timestamp(), revoked_by_actor_id = %s,
                  version = version + 1
           WHERE org_id = %s AND (issuer_actor_id = %s OR (%s AND target_account_id = %s))
             AND revoked_at IS NULL AND accepted_at IS NULL AND expires_at > statement_timestamp()""",
        (operator.actor_id, member.org_id, member.actor_id, action in _DEPARTURES, member.account_id),
    )
    if action in _DEPARTURES:
        tx.execute(
            "DELETE FROM project_members WHERE org_id = %s AND actor_id = %s", (member.org_id, member.actor_id),
        )
        tx.execute(
            """UPDATE actors SET enabled = false, version = version + 1
               WHERE org_id = %s AND enabled AND (id = %s OR (kind = 'personal' AND owner_id = %s))""",
            (member.org_id, member.actor_id, member.actor_id),
        )


def _apply(tx: Tx, operator: Membership, target: Membership, action: str, expected_version: int) -> Membership:
    if action not in _permissions(operator.role, operator.id == target.id, target.role):
        raise HTTPException(403, "当前角色无权执行此成员操作")
    expect_version(target.version, expected_version)
    if action not in _valid_actions(target.role, target.status):
        raise HTTPException(409, "成员状态或角色已变更，请刷新后重试")
    if action == "leave" and target.role == "owner" and not _another_owner(tx, target.org_id, target.actor_id):
        raise HTTPException(409, "你是组织的最后一位所有者，请先转交所有权")

    # A direct caller can catch an HTTP conflict and continue the transaction.
    # A failed project handoff must not partially clear the member's access.
    with tx.transaction():
        if action in _REVOKE_ACCESS:
            _clear_sessions(tx, target.actor_id)
        if action in _STATUSES:
            handle_member_transition(tx, target.org_id, target.actor_id, action)
        if action in _REVOKE_ACCESS or action == "demote":
            _revoke(tx, operator, target, action)
        result = tx.execute(
            """UPDATE org_memberships SET role = %s, status = %s, version = version + 1,
                      removed_at = CASE WHEN %s THEN clock_timestamp() ELSE NULL END
               WHERE org_id = %s AND id = %s
               RETURNING id, org_id, account_id, actor_id, role, status, version""",
            (_ROLES.get(action, target.role), _STATUSES.get(action, target.status),
             action in _DEPARTURES, target.org_id, target.id),
        ).fetchone()
        if action == "transfer":
            tx.execute(
                """UPDATE org_memberships SET role = 'admin', version = version + 1
                   WHERE org_id = %s AND id = %s""", (operator.org_id, operator.id),
            )
        tx.execute(
            """INSERT INTO membership_events
                   (org_id, operator_id, operator_role, operator_version, membership_id, account_id, action,
                    previous_role, previous_status, result_role, result_status, result_version)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (operator.org_id, operator.actor_id, operator.role, operator.version, target.id, target.account_id,
             action, target.role, target.status, result["role"], result["status"], result["version"]),
        )
        if action in _REVOKE_ACCESS:
            from worklore.tasks.control import invalidate_access
            invalidate_access(tx, target.org_id)
        return Membership(**result)


def change_member(tx: Tx, operator: Actor, member_id: UUID, action: str, expected_version: int) -> Membership:
    current, target = _lock_members(tx, operator, member_id, action)
    return _apply(tx, current, target, action, expected_version)


def transfer_ownership(tx: Tx, owner: Actor, target: UUID) -> None:
    current, successor = _lock_members(tx, owner, target, "transfer")
    _apply(tx, current, successor, "transfer", successor.version)


def register_member_routes(app: FastAPI, templates: Jinja2Templates) -> None:
    @app.get("/org/members")
    def members(request: Request, q: Annotated[str, Query(max_length=64)] = "",
                page: Annotated[int, Query(ge=1, le=2_147_483_647)] = 1):
        q = q.strip()
        if not q.isprintable():
            raise HTTPException(422, "请按展示名或用户名搜索")
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            actor = session.actor
            shell = build_shell(tx, request, session, current="org.members")
            rows = tx.execute(
                """SELECT m.id, m.actor_id, m.role, m.status, m.version, c.login AS username, c.display_name,
                          a.enabled AND c.enabled AS enabled
                   FROM org_memberships m JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
                   JOIN accounts c ON c.id = m.account_id
                   WHERE m.org_id = %s AND m.status <> 'removed'
                     AND (strpos(lower(c.display_name), lower(%s)) > 0 OR strpos(c.login_key, %s) > 0)
                   ORDER BY CASE m.role WHEN 'owner' THEN 1 WHEN 'admin' THEN 2 ELSE 3 END,
                            c.login_key, m.id
                   LIMIT %s OFFSET %s""",
                (actor.org_id, q, normalize_login(q), _PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE),
            ).fetchall()
            sole_owner = session.role == "owner" and not _another_owner(tx, actor.org_id, actor.id)
        for row in rows:
            own = row["actor_id"] == actor.id
            choices = _permissions(session.role, own, row["role"])
            valid = _valid_actions(row["role"], row["status"])
            if not row["enabled"]:
                valid &= {"remove"}
            if own and sole_owner:
                valid.discard("leave")
            row["own"] = own
            row["actions"] = [action for action in choices if action in valid]
        return render(request, templates, "members.html", {
            "shell": shell, "uuid4": uuid4, "members": rows[:_PAGE_SIZE], "sole_owner": sole_owner,
            "q": q, "page": page, "has_next": len(rows) > _PAGE_SIZE,
        })

    @app.post("/org/members/{member_id}")
    def update_member(
        request: Request, member_id: UUID, action: Annotated[str, Form(max_length=16)],
        command_id: Annotated[UUID, Form()], context_version: Annotated[int, Form(ge=1)],
        expected_version: Annotated[int, Form(ge=1)], csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            current, target = _lock_members(tx, session.actor, member_id, action)
            command = Command.prepare(session.actor, command_id, f"member.{action}", [member_id, expected_version])
            if not command.receipt(tx):
                result = _apply(tx, current, target, action, expected_version)
                command.record(tx, result.id, result.version, {
                    "role": current.role, "membership_id": str(current.id), "membership_version": current.version,
                    "actor_version": session.actor_version, "target_version": target.version,
                    "target_role": target.role, "target_status": target.status,
                })
        return RedirectResponse("/organizations" if action == "leave" else "/org/members", 303)
