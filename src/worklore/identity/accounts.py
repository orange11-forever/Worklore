from dataclasses import dataclass
from secrets import token_urlsafe
from unicodedata import normalize
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException

from worklore.db import Tx

_passwords = PasswordHasher()
_dummy_hash = _passwords.hash(token_urlsafe(32))


@dataclass(frozen=True)
class Actor:
    id: UUID
    org_id: UUID
    kind: str
    owner_id: UUID | None


def normalize_login(login: str) -> str:
    return normalize("NFKC", login.strip()).casefold()


def validate_display_name(display_name: str) -> str:
    name = display_name.strip()
    if not 1 <= len(name) <= 64 or not name.isprintable():
        raise HTTPException(422, "展示名须为 1 到 64 个可显示字符")
    return name


def validate_password(password: str) -> None:
    if not 12 <= len(password) <= 1024:
        raise HTTPException(422, "密码长度须在 12 到 1024 个字符之间")


def hash_password(password: str) -> str:
    return _passwords.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _passwords.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def create_account(tx: Tx, login: str, display_name: str, password: str) -> UUID:
    login = login.strip()
    key = normalize_login(login)
    if not 1 <= len(login) <= 64 or not key.isprintable() or any(c.isspace() for c in key):
        raise HTTPException(422, "用户名须为 1 到 64 个可显示字符，中间不能含空白")
    name = validate_display_name(display_name)
    validate_password(password)
    row = tx.execute(
        """INSERT INTO accounts (login, login_key, display_name, password_hash)
           VALUES (%s, %s, %s, %s) ON CONFLICT (login_key) DO NOTHING RETURNING id""",
        (login, key, name, hash_password(password)),
    ).fetchone()
    if row is None:
        raise HTTPException(409, "此用户名已被使用")
    return row["id"]


def authenticate(tx: Tx, login: str, password: str) -> UUID | None:
    # Password rotation must not skip a concurrent login that used the old hash.
    key = normalize_login(login)
    row = tx.execute(
        "SELECT id, password_hash FROM accounts WHERE login_key = %s AND enabled FOR SHARE",
        (key if "\x00" not in key else "",),
    ).fetchone()
    if verify_password(row["password_hash"] if row else _dummy_hash, password) and row:
        return row["id"]
    return None


def add_member(tx: Tx, account_id: UUID, org_id: UUID, role: str, *, slug: str | None = None) -> UUID:
    # Registry uses Actor for authorization. Load it after the identity module
    # has initialized so both account creation and invitations use this path.
    from worklore.agents.registry import ensure_assistant
    from worklore.identity.session import lock_organization

    if role not in {"owner", "admin", "member"}:
        raise HTTPException(422, "组织角色无效")
    lock_organization(tx, org_id)
    account = tx.execute(
        "SELECT display_name FROM accounts WHERE id = %s AND enabled FOR SHARE", (account_id,),
    ).fetchone()
    if account is None:
        raise HTTPException(404, "账号不可用")
    member = tx.execute(
        """SELECT m.id, m.status, a.enabled FROM org_memberships m JOIN actors a ON a.id = m.actor_id
           WHERE m.account_id = %s AND m.org_id = %s AND m.status <> 'removed' FOR SHARE OF m, a""",
        (account_id, org_id),
    ).fetchone()
    if member:
        if member["status"] != "active" or not member["enabled"]:
            raise HTTPException(403, "组织身份已停用")
        return member["id"]
    with tx.transaction():
        row = tx.execute(
            """WITH actor AS (
                   INSERT INTO actors (org_id, kind, slug, display_name)
                   VALUES (%s, 'human', %s, %s) RETURNING id, org_id
               )
               INSERT INTO org_memberships (account_id, org_id, actor_id, role)
               SELECT %s, org_id, id, %s FROM actor RETURNING id, actor_id""",
            (org_id, slug or f"member-{uuid4().hex}", account["display_name"], account_id, role),
        ).fetchone()
        ensure_assistant(tx, Actor(row["actor_id"], org_id, "human", None))
    return row["id"]


def resolve_member(tx: Tx, account_id: UUID, org_id: UUID) -> Actor:
    row = tx.execute(
        """SELECT a.id, a.org_id, a.kind, a.owner_id FROM org_memberships m
           JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           JOIN accounts c ON c.id = m.account_id
           WHERE m.account_id = %s AND m.org_id = %s AND m.status = 'active'
             AND a.kind = 'human' AND a.enabled AND c.enabled FOR SHARE OF m, a, c""",
        (account_id, org_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "组织身份不可用")
    return Actor(**row)
