from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from uuid import UUID

from fastapi import HTTPException, Request

from worklore.db import Tx
from worklore.identity.accounts import Actor, authenticate, hash_password

__all__ = [
    "LOGIN_AGE",
    "LOGIN_COOKIE",
    "SESSION_AGE",
    "SESSION_COOKIE",
    "Actor",
    "Session",
    "check_account_write",
    "check_org_write",
    "check_write",
    "close_session",
    "current_actor",
    "find_account_session",
    "find_session",
    "find_session_by_id",
    "hash_password",
    "lock_organization",
    "matches_csrf",
    "open_session",
]

SESSION_COOKIE = "worklore_session"
LOGIN_COOKIE = "worklore_login"
SESSION_AGE = timedelta(hours=12)
LOGIN_AGE = 15 * 60


@dataclass(frozen=True)
class Session:
    session_id: bytes = field(repr=False)
    account_id: UUID
    login: str
    display_name: str
    csrf_token: str = field(repr=False)
    context_version: int
    actor: Actor | None = None
    actor_version: int | None = None
    role: str | None = None
    membership_version: int | None = None

    @property
    def is_admin(self) -> bool:
        return self.actor is not None and self.role in {"owner", "admin"}


def matches_csrf(expected: str | None, supplied: str | None) -> bool:
    return bool(
        expected and supplied and len(expected) == len(supplied) == 43
        and expected.isascii() and supplied.isascii() and compare_digest(expected, supplied)
    )


def _token_hash(token: str | None) -> bytes | None:
    if token and len(token) == 43 and token.isascii():
        return sha256(token.encode("ascii")).digest()
    return None


def open_session(tx: Tx, username: str, password: str, previous: str | None) -> str | None:
    account_id = authenticate(tx, username, password)
    if account_id is None:
        return None

    # Suspension and departure lock selected sessions before the membership.
    # Finish replacing the old session in that order and leave busy cleanup
    # rows for the next login rather than waiting on another user's session.
    close_session(tx, previous)
    tx.execute(
        """DELETE FROM sessions WHERE token_hash IN (
               SELECT token_hash FROM sessions WHERE expires_at <= CURRENT_TIMESTAMP
               ORDER BY expires_at LIMIT 100 FOR UPDATE SKIP LOCKED
           )"""
    )
    choices = tx.execute(
        """SELECT a.id FROM org_memberships m JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           WHERE m.account_id = %s AND m.status = 'active' AND a.kind = 'human' AND a.enabled
           LIMIT 2 FOR SHARE OF m, a""", (account_id,),
    ).fetchall()
    actor_id = choices[0]["id"] if len(choices) == 1 else None
    token = token_urlsafe(32)
    tx.execute(
        """
        INSERT INTO sessions (token_hash, account_id, actor_id, csrf_token, expires_at)
        VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP + %s)
        """,
        (_token_hash(token), account_id, actor_id, token_urlsafe(32), SESSION_AGE),
    )
    return token


def find_session_by_id(tx: Tx, session_id: bytes, *, lock: bool = False) -> Session | None:
    # Lock the account before its session, matching password rotation and revocation.
    query = """
        SELECT c.id AS account_id, c.login, c.display_name, s.csrf_token, s.context_version, s.actor_id
        FROM accounts c JOIN sessions s ON s.account_id = c.id
        WHERE s.token_hash = %s AND s.expires_at > clock_timestamp() AND c.enabled
    """
    if lock:
        query += " FOR SHARE OF c FOR UPDATE OF s"
    row = tx.execute(query, (session_id,)).fetchone()
    if row is None:
        return None
    actor_id = row.pop("actor_id")
    if actor_id is not None:
        query = """
            SELECT a.id, a.org_id, a.kind, a.owner_id, a.version AS actor_version,
                   m.role, m.version AS membership_version
            FROM org_memberships m JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
            WHERE m.actor_id = %s AND m.account_id = %s AND m.status = 'active'
              AND a.kind = 'human' AND a.enabled
        """
        if lock:
            query += " FOR SHARE OF m, a"
        member = tx.execute(query, (actor_id, row["account_id"])).fetchone()
        if member:
            actor = Actor(member["id"], member["org_id"], member["kind"], member["owner_id"])
            return Session(session_id=session_id, **row, actor=actor, actor_version=member["actor_version"],
                           role=member["role"], membership_version=member["membership_version"])
    return Session(session_id=session_id, **row)


def find_account_session(tx: Tx, token: str | None, *, lock: bool = False) -> Session | None:
    digest = _token_hash(token)
    return find_session_by_id(tx, digest, lock=lock) if digest is not None else None


def find_session(tx: Tx, token: str | None, *, lock: bool = False) -> Session | None:
    session = find_account_session(tx, token, lock=lock)
    return session if session and session.actor is not None else None


def close_session(tx: Tx, token: str | None) -> None:
    digest = _token_hash(token)
    if digest is not None:
        tx.execute("DELETE FROM sessions WHERE token_hash = %s", (digest,))


def current_actor(request: Request) -> Actor:
    with request.app.state.transaction() as tx:
        session = find_session(tx, request.cookies.get(SESSION_COOKIE))
    if session is None:
        raise HTTPException(401, "请先登录")
    return session.actor


def check_account_write(tx: Tx, request: Request, csrf_token: str | None, *, lock: bool = True) -> Session:
    session = find_account_session(tx, request.cookies.get(SESSION_COOKIE), lock=lock)
    if session is None:
        raise HTTPException(401, "请先登录")
    context_version = getattr(request.state, "context_version", None)
    if context_version is not None and context_version != session.context_version:
        raise HTTPException(409, "工作空间已切换，请刷新后重试")
    if not matches_csrf(session.csrf_token, csrf_token):
        raise HTTPException(403, "页面会话已失效，请刷新后重试")
    return session


def check_write(tx: Tx, request: Request, csrf_token: str | None, *, lock: bool = True) -> Session:
    session = check_account_write(tx, request, csrf_token, lock=lock)
    if session.actor is None:
        raise HTTPException(403, "请先选择有效的组织")
    if getattr(request.state, "context_version", None) is None:
        raise HTTPException(422, "缺少组织版本，请刷新后重试")
    return session


def lock_organization(tx: Tx, org_id: UUID) -> None:
    """Serialize membership and role changes without blocking foreign-key checks."""
    if not tx.execute(
        "SELECT id FROM organizations WHERE id = %s FOR NO KEY UPDATE", (org_id,),
    ).fetchone():
        raise HTTPException(404, "组织不可用")


def check_org_write(tx: Tx, request: Request, csrf_token: str | None) -> Session:
    # Resolve the scope before taking row locks. Another administrator may be
    # changing this very membership or invalidating its sessions.
    original = check_write(tx, request, csrf_token, lock=False)
    lock_organization(tx, original.actor.org_id)
    current = check_write(tx, request, csrf_token, lock=True)
    if current.actor != original.actor:
        raise HTTPException(409, "组织身份已变更，请刷新后重试")
    return current
