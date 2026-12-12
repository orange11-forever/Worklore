from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request

from worklore.db import Tx


SESSION_COOKIE = "worklore_session"
LOGIN_COOKIE = "worklore_login"
SESSION_AGE = timedelta(hours=12)
LOGIN_AGE = 15 * 60
_passwords = PasswordHasher()
_dummy_hash = _passwords.hash(token_urlsafe(32))


@dataclass(frozen=True)
class Actor:
    id: UUID
    org_id: UUID
    kind: str
    owner_id: UUID | None


@dataclass(frozen=True)
class Session:
    actor: Actor
    display_name: str
    csrf_token: str
    is_admin: bool
    actor_version: int


def hash_password(password: str) -> str:
    return _passwords.hash(password)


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
    row = tx.execute(
        """
        SELECT id, password_hash FROM actors
        WHERE slug = %s AND kind = 'human' AND enabled
        """,
        (username,),
    ).fetchone()
    try:
        valid = _passwords.verify(row["password_hash"] if row else _dummy_hash, password)
    except (VerificationError, InvalidHashError):
        return None
    if not valid or row is None:
        return None

    token = token_urlsafe(32)
    tx.execute("DELETE FROM sessions WHERE expires_at <= CURRENT_TIMESTAMP")
    close_session(tx, previous)
    tx.execute(
        """
        INSERT INTO sessions (token_hash, actor_id, csrf_token, expires_at)
        VALUES (%s, %s, %s, CURRENT_TIMESTAMP + %s)
        """,
        (_token_hash(token), row["id"], token_urlsafe(32), SESSION_AGE),
    )
    return token


def find_session(tx: Tx, token: str | None, *, lock: bool = False) -> Session | None:
    digest = _token_hash(token)
    if digest is None:
        return None
    query = """
        SELECT a.id, a.org_id, a.kind, a.owner_id, a.display_name, a.is_admin, a.version, s.csrf_token
        FROM sessions AS s JOIN actors AS a ON a.id = s.actor_id
        WHERE s.token_hash = %s AND s.expires_at > CURRENT_TIMESTAMP
          AND a.kind = 'human' AND a.enabled
    """
    if lock:
        query += " FOR SHARE OF s, a"
    row = tx.execute(query, (digest,)).fetchone()
    if row is None:
        return None
    actor = Actor(row["id"], row["org_id"], row["kind"], row["owner_id"])
    return Session(actor, row["display_name"], row["csrf_token"], row["is_admin"], row["version"])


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


def check_write(tx: Tx, request: Request, csrf_token: str | None, *, lock: bool = False) -> Session:
    session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=lock)
    if session is None:
        raise HTTPException(401, "请先登录")
    if not matches_csrf(session.csrf_token, csrf_token):
        raise HTTPException(403, "页面会话已失效，请刷新后重试")
    return session
