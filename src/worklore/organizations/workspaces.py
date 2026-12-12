import json
from collections.abc import Callable
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from worklore.db import Tx
from worklore.identity.accounts import add_member, resolve_member
from worklore.identity.commands import command_conflict, command_lock
from worklore.identity.session import (
    SESSION_COOKIE,
    Session,
    check_account_write,
    find_account_session,
    find_session_by_id,
)
from worklore.ui.context import build_shell
from worklore.ui.render import render


def account_command(
    tx: Tx, account_id: UUID, command_id: UUID, action: str, payload, operation: Callable[[], UUID],
) -> UUID:
    """Serialize retries even before the organization or membership exists."""
    encoded = json.dumps([action, payload], sort_keys=True, separators=(",", ":"), default=str).encode()
    digest = sha256(encoded).hexdigest()
    command_lock(tx, account_id, command_id)
    receipt = tx.execute(
        """SELECT input_digest, result_id FROM workspace_commands
           WHERE account_id = %s AND command_id = %s""",
        (account_id, command_id),
    ).fetchone()
    if receipt:
        if receipt["input_digest"] != digest:
            raise command_conflict()
        return receipt["result_id"]
    # Roll back partial work even when the caller handles a business error
    # and continues its outer transaction (e.g. a declined membership).
    with tx.transaction():
        result = operation()
        tx.execute(
            """INSERT INTO workspace_commands (account_id, command_id, action, input_digest, result_id)
               VALUES (%s, %s, %s, %s, %s)""",
            (account_id, command_id, action, digest, result),
        )
    return result


def create_org(tx: Tx, account_id: UUID, name: str, command_id: UUID) -> UUID:
    name = name.strip()
    if not 1 <= len(name) <= 120 or any(not c.isprintable() and c != "　" for c in name):
        raise HTTPException(422, "请填写 1 到 120 个字符的组织名称")

    def create() -> UUID:
        org_id = tx.execute(
            "INSERT INTO organizations (slug, name) VALUES (%s, %s) RETURNING id",
            (f"org-{uuid4().hex}", name),
        ).fetchone()["id"]
        add_member(tx, account_id, org_id, "owner")
        return org_id

    return account_command(tx, account_id, command_id, "create_org", [name], create)


def switch_org(tx: Tx, session_id: bytes, org_id: UUID, expected_context: int) -> Session:
    session = find_session_by_id(tx, session_id, lock=True)
    if session is None:
        raise HTTPException(401, "请先登录")
    if expected_context != session.context_version:
        raise HTTPException(409, "当前组织已变更，请刷新后重新选择")
    if session.actor and session.actor.org_id == org_id:
        return session
    actor = resolve_member(tx, session.account_id, org_id)
    tx.execute(
        """UPDATE sessions SET actor_id = %s, context_version = context_version + 1, csrf_token = %s
           WHERE token_hash = %s""",
        (actor.id, token_urlsafe(32), session_id),
    )
    updated = find_session_by_id(tx, session_id)
    if updated is None or updated.actor is None:
        raise HTTPException(401, "请重新登录")
    return updated


def register_workspace_routes(app: FastAPI, templates: Jinja2Templates) -> None:
    @app.get("/organizations")
    def organizations(request: Request):
        with app.state.transaction() as tx:
            session = find_account_session(tx, request.cookies.get(SESSION_COOKIE))
            if session is None:
                return RedirectResponse("/", 303)
            shell = build_shell(tx, request, session, current="organizations")
        return render(request, templates, "organizations.html", {"shell": shell, "uuid4": uuid4})

    @app.post("/organizations")
    def create_organization(
        request: Request, name: Annotated[str, Form(max_length=120)], command_id: Annotated[UUID, Form()],
        context_version: Annotated[int, Form(ge=1)], csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = check_account_write(tx, request, csrf_token)
            org_id = create_org(tx, session.account_id, name, command_id)
            switch_org(tx, session.session_id, org_id, context_version)
        return RedirectResponse("/inbox", 303)

    @app.post("/session/organization")
    def select_organization(
        request: Request, org_id: Annotated[UUID, Form()], context_version: Annotated[int, Form(ge=1)],
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = check_account_write(tx, request, csrf_token)
            switch_org(tx, session.session_id, org_id, context_version)
        return RedirectResponse("/inbox", 303)
