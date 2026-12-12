import hmac
import json
import os
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from worklore.db import Tx
from worklore.identity.accounts import (
    create_account,
    hash_password,
    normalize_login,
    validate_display_name,
    validate_password,
    verify_password,
)
from worklore.identity.commands import command_conflict
from worklore.identity.session import (
    LOGIN_AGE,
    SESSION_COOKIE,
    Session,
    check_account_write,
    find_account_session,
    matches_csrf,
)
from worklore.ui.context import build_shell
from worklore.ui.render import render
from worklore.ui.shell import theme_preference

REGISTER_COOKIE = "worklore_register"
CommandID = Annotated[UUID, Form()]
Version = Annotated[int, Form(ge=1)]
Csrf = Annotated[str | None, Form()]
Password = Annotated[str, Form(max_length=1024)]


def registration_enabled() -> bool:
    return os.getenv("WORKLORE_ALLOW_REGISTRATION", "true").strip().lower() == "true"


def register(tx: Tx, login: str, display_name: str, password: str) -> UUID:
    if not registration_enabled():
        raise HTTPException(403, "当前工作空间未开放注册")
    return create_account(tx, login, display_name, password)


def _count_attempts(tx: Tx, limits: dict[tuple[str | None, ...], int]) -> bool:
    """Commit this short transaction even if subsequent credential checks fail."""
    tx.execute("DELETE FROM credential_attempts WHERE expires_at <= statement_timestamp()")
    for scope, limit in limits.items():
        bucket = sha256(json.dumps(scope).encode()).digest()
        counted = tx.execute(
            """INSERT INTO credential_attempts (bucket) VALUES (%s)
               ON CONFLICT (bucket) DO UPDATE SET attempts = credential_attempts.attempts + 1
               WHERE credential_attempts.attempts < %s RETURNING attempts""",
            (bucket, limit),
        ).fetchone()
        if counted is None:
            return False
    return True


def allow_attempt(tx: Tx, request: Request, login: str, action: str) -> bool:
    host = request.client.host if request.client else ""
    return _count_attempts(tx, {(action, host, None): 80, (action, host, normalize_login(login)): 8})


def change_password(tx: Tx, account_id: UUID, current: str, replacement: str) -> None:
    validate_password(replacement)
    account = tx.execute(
        "SELECT password_hash FROM accounts WHERE id = %s AND enabled FOR UPDATE", (account_id,),
    ).fetchone()
    if not account or not 1 <= len(current) <= 1024 or not verify_password(account["password_hash"], current):
        raise HTTPException(403, "当前密码不正确")
    tx.execute(
        """UPDATE accounts SET password_hash = %s, credential_version = credential_version + 1
           WHERE id = %s""", (hash_password(replacement), account_id),
    )
    tx.execute("DELETE FROM sessions WHERE account_id = %s", (account_id,))


def _require_anonymous(tx: Tx, request: Request) -> None:
    if find_account_session(tx, request.cookies.get(SESSION_COOKIE)) is not None:
        raise HTTPException(409, "当前浏览器已登录。要注册新账号，请先从账号菜单退出登录。")


def _submit_registration(
    tx: Tx, command_id: UUID, token: str, username: str, display_name: str, password: str,
) -> None:
    form = tx.execute(
        """SELECT input_digest FROM registration_forms
           WHERE command_id = %s AND session_hash = %s AND expires_at > clock_timestamp()
           FOR UPDATE""",
        (command_id, sha256(token.encode()).digest()),
    ).fetchone()
    if form is None:
        raise HTTPException(403, "注册页面已失效，请刷新后重试")
    # Only the browser holds the random key. A receipt alone cannot test password guesses.
    payload = json.dumps([username, display_name, password]).encode()
    digest = hmac.digest(token.encode(), payload, "sha256")
    if form["input_digest"] is not None:
        if not hmac.compare_digest(form["input_digest"], digest):
            raise command_conflict()
        return
    register(tx, username, display_name, password)
    tx.execute("UPDATE registration_forms SET input_digest = %s WHERE command_id = %s", (digest, command_id))


def _profile_command(
    tx: Tx, request: Request, csrf_token: str | None, command_id: UUID, action: str, payload=(),
) -> Session | None:
    # Lock the account before any individual session. After waiting, recheck both
    # the session and context before acting on the user's other devices.
    session = check_account_write(tx, request, csrf_token, lock=False)
    tx.execute("SELECT id FROM accounts WHERE id = %s FOR UPDATE", (session.account_id,))
    session = check_account_write(tx, request, csrf_token)
    digest = sha256(session.session_id + json.dumps(payload).encode()).digest()
    receipt = tx.execute(
        "SELECT action, input_digest FROM profile_commands WHERE account_id = %s AND command_id = %s",
        (session.account_id, command_id),
    ).fetchone()
    if receipt:
        if receipt["action"] != action or receipt["input_digest"] != digest:
            raise command_conflict()
        return None
    tx.execute(
        """INSERT INTO profile_commands (account_id, command_id, action, input_digest)
           VALUES (%s, %s, %s, %s)""",
        (session.account_id, command_id, action, digest),
    )
    return session


def register_account_routes(app: FastAPI, templates: Jinja2Templates, cookie_options: dict) -> None:
    @app.get("/register")
    def registration_page(request: Request):
        theme = theme_preference(request)
        if not registration_enabled():
            return templates.TemplateResponse(request, "register.html", {"enabled": False, "theme": theme},
                                              status_code=403)
        token, command_id = token_urlsafe(32), uuid4()
        with app.state.transaction() as tx:
            _require_anonymous(tx, request)
            tx.execute("DELETE FROM registration_forms WHERE expires_at <= statement_timestamp()")
            tx.execute(
                """INSERT INTO registration_forms (command_id, session_hash, expires_at)
                   VALUES (%s, %s, clock_timestamp() + %s)""",
                (command_id, sha256(token.encode()).digest(), timedelta(seconds=LOGIN_AGE)),
            )
        response = templates.TemplateResponse(request, "register.html", {
            "enabled": True, "csrf_token": token, "command_id": command_id, "theme": theme,
        })
        response.set_cookie(REGISTER_COOKIE, token, max_age=LOGIN_AGE, **cookie_options)
        return response

    @app.post("/accounts")
    def signup(
        request: Request, command_id: CommandID, username: Annotated[str, Form(max_length=64)],
        display_name: Annotated[str, Form(max_length=64)], password: Password, csrf_token: Csrf = None,
    ):
        if not registration_enabled():
            raise HTTPException(403, "当前工作空间未开放注册")
        token = request.cookies.get(REGISTER_COOKIE)
        if not token or not matches_csrf(token, csrf_token):
            raise HTTPException(403, "注册页面已失效，请刷新后重试")
        with app.state.transaction() as tx:
            _require_anonymous(tx, request)
            allowed = allow_attempt(tx, request, username, "register")
        try:
            if not allowed:
                raise HTTPException(429, "注册尝试过于频繁，请稍后再试")
            with app.state.transaction() as tx:
                _submit_registration(tx, command_id, token, username, display_name, password)
        except HTTPException as exc:
            if exc.status_code not in (409, 422, 429):
                raise
            return templates.TemplateResponse(request, "register.html", {
                "enabled": True, "csrf_token": token, "command_id": command_id,
                "theme": theme_preference(request), "username": username, "display_name": display_name,
                "error": exc.detail,
            }, status_code=exc.status_code)
        return RedirectResponse("/?registered=1", 303)

    def account_form(request: Request, error: HTTPException | None = None):
        with app.state.transaction() as tx:
            session = find_account_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if session is None:
                return RedirectResponse("/", 303)
            shell = build_shell(tx, request, session, current="account")
            profile = tx.execute(
                """SELECT profile_version, (SELECT count(*) FROM sessions s
                       WHERE s.account_id = c.id AND s.token_hash <> %s AND s.expires_at > clock_timestamp()
                   ) AS other_sessions FROM accounts c WHERE id = %s""",
                (session.session_id, session.account_id),
            ).fetchone()
        notices = {"profile": "个人资料已保存。", "sessions": "已退出其他会话。"}
        return render(request, templates, "profile.html", {
            **profile, "shell": shell, "uuid4": uuid4,
            "message": notices.get(request.query_params.get("saved")) if not error else None,
            "error": error.detail if error else None,
        }, status_code=error.status_code if error else 200)

    @app.get("/account")
    def account_page(request: Request):
        return account_form(request)

    @app.post("/account/profile")
    def profile(
        request: Request, command_id: CommandID, context_version: Version, expected_version: Version,
        display_name: Annotated[str, Form(max_length=64)], csrf_token: Csrf = None,
    ):
        with app.state.transaction() as tx:
            session = _profile_command(
                tx, request, csrf_token, command_id, "profile", [expected_version, display_name.strip()],
            )
            if session:
                name = validate_display_name(display_name)
                updated = tx.execute(
                    """UPDATE accounts SET display_name = %s, profile_version = profile_version + 1
                       WHERE id = %s AND profile_version = %s RETURNING id""",
                    (name, session.account_id, expected_version),
                ).fetchone()
                if not updated:
                    raise HTTPException(409, "个人资料已更新，请刷新后重试")
                tx.execute(
                    """UPDATE actors a SET display_name = %s FROM org_memberships m
                       WHERE m.actor_id = a.id AND m.org_id = a.org_id AND m.account_id = %s
                         AND m.status <> 'removed' AND a.kind = 'human'""",
                    (name, session.account_id),
                )
        return RedirectResponse("/account?saved=profile", 303)

    @app.post("/account/password")
    def password(
        request: Request, command_id: CommandID, context_version: Version,
        current: Password, replacement: Password, csrf_token: Csrf = None,
    ):
        # Charge only valid sessions, across all devices. Commit before checking the
        # password, then reauthorize under the normal account and session locks.
        with app.state.transaction() as tx:
            account_id = check_account_write(tx, request, csrf_token, lock=False).account_id
            allowed = _count_attempts(tx, {("password", str(account_id)): 8})
        session = None
        try:
            if not allowed:
                raise HTTPException(429, "修改密码尝试过于频繁，请稍后再试")
            with app.state.transaction() as tx:
                session = _profile_command(tx, request, csrf_token, command_id, "password")
                if session:
                    change_password(tx, session.account_id, current, replacement)
        except HTTPException as exc:
            if (session or not allowed) and "text/html" in request.headers.get("accept", ""):
                return account_form(request, exc)
            raise
        response = RedirectResponse("/?password_changed=1", 303)
        response.delete_cookie(SESSION_COOKIE, **cookie_options)
        return response

    @app.post("/account/sessions/revoke")
    def revoke(request: Request, command_id: CommandID, context_version: Version, csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            session = _profile_command(tx, request, csrf_token, command_id, "revoke")
            if session:
                tx.execute(
                    "DELETE FROM sessions WHERE account_id = %s AND token_hash <> %s",
                    (session.account_id, session.session_id),
                )
        return RedirectResponse("/account?saved=sessions", 303)
