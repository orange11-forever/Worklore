from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from worklore.db import Tx
from worklore.identity.accounts import Actor, add_member, normalize_login
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import (
    SESSION_COOKIE,
    Session,
    check_account_write,
    check_org_write,
    find_account_session,
    lock_organization,
)
from worklore.organizations.workspaces import account_command, switch_org
from worklore.ui.context import build_shell
from worklore.ui.render import render


@dataclass(frozen=True)
class InviteOnce:
    id: UUID
    token: str = field(repr=False)
    expires_at: datetime


def _now(tx: Tx) -> datetime:
    return tx.execute("SELECT clock_timestamp() AS instant").fetchone()["instant"].astimezone(UTC)


def _require_admin(tx: Tx, issuer: Actor) -> None:
    lock_organization(tx, issuer.org_id)
    allowed = tx.execute(
        """SELECT 1 FROM org_memberships m
           JOIN actors a ON a.id = m.actor_id AND a.org_id = m.org_id
           JOIN accounts c ON c.id = m.account_id
           WHERE m.actor_id = %s AND m.org_id = %s AND m.role IN ('owner', 'admin')
             AND m.status = 'active' AND a.kind = 'human' AND a.enabled AND c.enabled
           FOR SHARE OF m, a, c""",
        (issuer.id, issuer.org_id),
    ).fetchone()
    if not allowed:
        raise HTTPException(403, "需要组织所有者或管理员权限")


def issue_invite(
    tx: Tx, issuer: Actor, target_account: UUID | None = None, expiry: datetime | None = None,
) -> InviteOnce:
    _require_admin(tx, issuer)
    if target_account is not None and not tx.execute(
        "SELECT 1 FROM accounts WHERE id = %s AND enabled FOR SHARE", (target_account,),
    ).fetchone():
        raise HTTPException(404, "指定账号不可用，请核对用户名")
    created = _now(tx)
    expiry = expiry or created + timedelta(hours=48)
    if expiry.tzinfo is None or expiry <= created:
        raise HTTPException(422, "请指定有效的邀请到期时间")
    token = token_urlsafe(32)
    row = tx.execute(
        """INSERT INTO invitations
           (org_id, issuer_actor_id, target_account_id, token_hash, created_at, expires_at)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
        (issuer.org_id, issuer.id, target_account, sha256(token.encode()).digest(), created, expiry),
    ).fetchone()
    return InviteOnce(row["id"], token, expiry)


def _invalid_invite() -> HTTPException:
    return HTTPException(404, "邀请码不可用，请核对当前账号和邀请码，或联系邀请人重新生成。")


def _lock_destination(tx: Tx, token_hash: bytes) -> None:
    # Match the lock order of suspension and removal: organization first,
    # then sessions, invites and membership rows. Recheck the code under lock.
    row = tx.execute(
        "SELECT org_id FROM invitations WHERE token_hash = %s", (token_hash,),
    ).fetchone()
    if row:
        lock_organization(tx, row["org_id"])


def accept_invite(tx: Tx, account_id: UUID, token: str) -> UUID:
    token = token.strip()
    if len(token) != 43 or not token.isascii():
        raise _invalid_invite()
    token_hash = sha256(token.encode()).digest()
    _lock_destination(tx, token_hash)
    invite = tx.execute(
        """SELECT id, org_id, target_account_id, accepted_by_account_id,
                  accepted_membership_id, revoked_at, created_at, expires_at
           FROM invitations WHERE token_hash = %s FOR UPDATE""",
        (token_hash,),
    ).fetchone()
    if not invite or invite["revoked_at"] or invite["target_account_id"] not in (None, account_id):
        raise _invalid_invite()
    if invite["accepted_membership_id"]:
        if invite["accepted_by_account_id"] != account_id:
            raise _invalid_invite()
        return invite["accepted_membership_id"]
    if _now(tx) >= invite["expires_at"]:
        raise _invalid_invite()
    # A reusable link held before departure cannot authorize a fresh identity.
    if tx.execute(
        """SELECT 1 FROM org_memberships WHERE account_id = %s AND org_id = %s
           AND status = 'removed' AND removed_at >= %s""",
        (account_id, invite["org_id"], invite["created_at"]),
    ).fetchone():
        raise _invalid_invite()

    # Another code for this member can hold the membership lock. Recheck the
    # deadline after waiting, rolling back even if the caller catches the error.
    with tx.transaction():
        membership_id = add_member(tx, account_id, invite["org_id"], "member")
        accepted_at = _now(tx)
        if accepted_at >= invite["expires_at"]:
            raise _invalid_invite()
        tx.execute(
            """UPDATE invitations SET accepted_at = %s, accepted_by_account_id = %s,
                      accepted_membership_id = %s, version = version + 1 WHERE id = %s""",
            (accepted_at, account_id, membership_id, invite["id"]),
        )
    return membership_id


def revoke_invite(tx: Tx, issuer: Actor, invite_id: UUID, expected_version: int = 1) -> None:
    _require_admin(tx, issuer)
    invite = tx.execute(
        """SELECT accepted_at, revoked_at, expires_at, version FROM invitations
           WHERE id = %s AND org_id = %s FOR UPDATE""",
        (invite_id, issuer.org_id),
    ).fetchone()
    if not invite:
        raise HTTPException(404, "指定邀请不可用")
    revoked_at = _now(tx)
    if invite["accepted_at"] or invite["revoked_at"] or revoked_at >= invite["expires_at"]:
        raise HTTPException(409, "邀请已领取或已失效，请刷新后查看")
    expect_version(invite["version"], expected_version)
    tx.execute(
        """UPDATE invitations SET revoked_at = %s, revoked_by_actor_id = %s, version = version + 1
           WHERE id = %s AND org_id = %s""",
        (revoked_at, issuer.id, invite_id, issuer.org_id),
    )


def _history(tx: Tx, org_id: UUID):
    return tx.execute(
        """SELECT i.id, i.version, issuer.display_name AS issuer, target.login AS target_login,
                  i.created_at AT TIME ZONE 'Asia/Shanghai' AS created_at,
                  i.expires_at AT TIME ZONE 'Asia/Shanghai' AS expires_at,
                  i.expires_at <= clock_timestamp() AS expired,
                  i.revoked_at, i.accepted_at, recipient.login AS accepted_login
           FROM invitations i JOIN actors issuer ON issuer.id = i.issuer_actor_id AND issuer.org_id = i.org_id
           LEFT JOIN accounts target ON target.id = i.target_account_id
           LEFT JOIN accounts recipient ON recipient.id = i.accepted_by_account_id
           WHERE i.org_id = %s ORDER BY i.created_at DESC, i.id""",
        (org_id,),
    ).fetchall()


def _authority(session: Session) -> dict:
    if not session.is_admin:
        raise HTTPException(403, "需要组织所有者或管理员权限")
    return {
        "role": session.role,
        "membership_version": session.membership_version,
        "actor_version": session.actor_version,
    }


def register_invitation_routes(app: FastAPI, templates: Jinja2Templates) -> None:
    def invitations_page(tx: Tx, request: Request, session: Session, *, error="", **context):
        shell = build_shell(tx, request, session, current="org.invitations")
        return render(
            request, templates, "invite.html",
            {"shell": shell, "invitations": _history(tx, session.actor.org_id),
             "uuid4": uuid4, "error": error, **context},
            status_code=404 if error else 200,
        )

    @app.get("/invitations")
    def invitations(request: Request):
        with app.state.transaction() as tx:
            session = find_account_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if not session:
                return RedirectResponse("/", 303)
            if not session.is_admin:
                raise HTTPException(404, "指定页面不可用")
            return invitations_page(tx, request, session)

    @app.post("/invitations")
    def issue(
        request: Request, command_id: Annotated[UUID, Form()],
        context_version: Annotated[int, Form(ge=1)], expected_version: Annotated[int, Form(ge=1)],
        target_login: Annotated[str, Form(max_length=64)] = "",
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            authority = _authority(session)
            key = normalize_login(target_login)
            command = Command.prepare(session.actor, command_id, "issue_invite", [expected_version, key])
            previous = command.replay(tx)
            if previous:
                return invitations_page(tx, request, session, replay=previous)
            expect_version(1, expected_version)
            target = None
            if key:
                account = tx.execute(
                    "SELECT id FROM accounts WHERE login_key = %s AND enabled",
                    (key if key.isprintable() else "",),
                ).fetchone()
                if not account:
                    error = "指定账号不可用，请核对用户名"
                    if "text/html" in request.headers.get("accept", ""):
                        return invitations_page(tx, request, session, error=error)
                    raise HTTPException(404, error)
                target = account["id"]
            invite = issue_invite(tx, session.actor, target)
            command.record(tx, invite.id, 1, authority)
            return invitations_page(tx, request, session, issued=invite)

    @app.post("/invitations/{invite_id}/revoke")
    def revoke(
        request: Request, invite_id: UUID, command_id: Annotated[UUID, Form()],
        context_version: Annotated[int, Form(ge=1)], expected_version: Annotated[int, Form(ge=1)],
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            authority = _authority(session)
            command = Command.prepare(session.actor, command_id, "revoke_invite", [invite_id, expected_version])
            if not command.replay(tx):
                revoke_invite(tx, session.actor, invite_id, expected_version)
                command.record(tx, invite_id, expected_version + 1, authority)
        return RedirectResponse("/invitations", 303)

    def join_page(tx: Tx, request: Request, session: Session, *, error=""):
        return render(
            request, templates, "join.html",
            {"shell": build_shell(tx, request, session, current="join"), "uuid4": uuid4, "error": error},
            status_code=404 if error else 200,
        )

    @app.get("/invitations/accept")
    def join(request: Request):
        with app.state.transaction() as tx:
            session = find_account_session(tx, request.cookies.get(SESSION_COOKIE))
            if not session:
                return RedirectResponse("/", 303)
            return join_page(tx, request, session)

    @app.post("/invitations/accept")
    def accept(
        request: Request, command_id: Annotated[UUID, Form()],
        context_version: Annotated[int, Form(ge=1)], token: Annotated[str, Form()],
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            check_account_write(tx, request, csrf_token, lock=False)
            digest = sha256(token.strip().encode()).digest()
            _lock_destination(tx, digest)
            session = check_account_write(tx, request, csrf_token)
            try:
                membership_id = account_command(
                    tx, session.account_id, command_id, "accept_invite", [digest.hex()],
                    lambda: accept_invite(tx, session.account_id, token),
                )
            except HTTPException as exc:
                if exc.status_code == 404 and "text/html" in request.headers.get("accept", ""):
                    return join_page(tx, request, session, error=exc.detail)
                raise
            # A replay must never select a new generation of the same membership.
            member = tx.execute(
                """SELECT org_id FROM org_memberships
                   WHERE id = %s AND account_id = %s AND status = 'active' FOR SHARE""",
                (membership_id, session.account_id),
            ).fetchone()
            if not member:
                raise HTTPException(409, "原成员身份已失效，请向组织管理员申请新邀请")
            switch_org(tx, session.session_id, member["org_id"], context_version)
        return RedirectResponse("/inbox", 303)
