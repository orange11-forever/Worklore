import os
from functools import partial
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from worklore.db import PACKAGE, ROOT, Tx, database_url, transaction
from worklore.identity.admin import apply_admin_command
from worklore.identity.session import (
    LOGIN_AGE,
    LOGIN_COOKIE,
    SESSION_AGE,
    SESSION_COOKIE,
    Session,
    close_session,
    find_session,
    matches_csrf,
    open_session,
)


ROLE_LABELS = {"owner": "项目负责人", "technical": "技术决策与验收"}


def _check_write(tx: Tx, request: Request, csrf_token: str | None, *, lock: bool = False) -> Session:
    session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=lock)
    if session is None:
        raise HTTPException(401, "请先登录")
    if not matches_csrf(session.csrf_token, csrf_token):
        raise HTTPException(403, "页面会话已失效，请刷新后重试")
    return session


def create_app(*, dsn: str | None = None) -> FastAPI:
    app = FastAPI(title="Worklore", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.transaction = partial(transaction, dsn or database_url())
    secure_cookies = os.getenv("WORKLORE_SECURE_COOKIES", "false").lower() == "true"
    cookie_options = {"httponly": True, "secure": secure_cookies, "samesite": "lax", "path": "/"}
    templates = Jinja2Templates(directory=PACKAGE / "templates")
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), name="static")
    brand = PACKAGE / "static" / "brand"
    app.mount("/brand", StaticFiles(directory=brand if brand.is_dir() else ROOT / "docs" / "brand"))

    @app.middleware("http")
    async def response_headers(request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith(("/brand/", "/static/")):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    def login_page(request: Request, error: str = "", status: int = 401):
        token = token_urlsafe(32)
        response = templates.TemplateResponse(
            request, "login.html", {"csrf_token": token, "error": error}, status_code=status
        )
        response.set_cookie(LOGIN_COOKIE, token, max_age=LOGIN_AGE, **cookie_options)
        return response

    @app.get("/")
    def home(request: Request):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE))
            if session is None:
                return login_page(request)
            actor = session.actor
            projects = tx.execute(
                """
                SELECT p.id, p.slug, p.name, p.tool_call_limit, p.version, m.role
                FROM project_members AS m JOIN projects AS p ON p.id = m.project_id
                WHERE m.actor_id = %s AND m.org_id = %s ORDER BY p.name, p.id
                """,
                (actor.id, actor.org_id),
            ).fetchall()
            agents = tx.execute(
                """
                SELECT id, display_name, enabled, version FROM actors
                WHERE org_id = %s AND kind = 'org_agent' ORDER BY slug
                """,
                (actor.org_id,),
            ).fetchall() if session.is_admin else []
        return templates.TemplateResponse(
            request,
            "home.html",
            {"session": session, "projects": projects, "agents": agents, "roles": ROLE_LABELS, "uuid4": uuid4},
        )

    @app.post("/session")
    def login(
        request: Request,
        username: Annotated[str, Form(min_length=1, max_length=64)],
        password: Annotated[str, Form(min_length=1, max_length=1024)],
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        if not matches_csrf(request.cookies.get(LOGIN_COOKIE), csrf_token):
            return login_page(request, "页面会话已失效，请重试", 403)
        with app.state.transaction() as tx:
            token = open_session(tx, username.strip(), password, request.cookies.get(SESSION_COOKIE))
        if token is None:
            return login_page(request, "账号或密码不正确")
        response = RedirectResponse("/", 303)
        response.set_cookie(SESSION_COOKIE, token, max_age=int(SESSION_AGE.total_seconds()), **cookie_options)
        response.delete_cookie(LOGIN_COOKIE, **cookie_options)
        return response

    @app.delete("/session", status_code=204)
    def logout(request: Request, x_csrf_token: Annotated[str | None, Header()] = None):
        with app.state.transaction() as tx:
            _check_write(tx, request, x_csrf_token)
            close_session(tx, request.cookies.get(SESSION_COOKIE))
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, **cookie_options)
        return response

    @app.post("/projects/{project_id}/limits")
    def project_limits(
        request: Request,
        project_id: UUID,
        command_id: Annotated[UUID, Form()],
        expected_version: Annotated[int, Form(ge=1)],
        tool_call_limit: Annotated[int, Form(ge=0, le=20)],
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = _check_write(tx, request, csrf_token, lock=True)
            apply_admin_command(
                tx, session, target_id=project_id, command_id=command_id,
                expected_version=expected_version, tool_call_limit=tool_call_limit,
            )
        return RedirectResponse("/", 303)

    @app.post("/agents/{agent_id}/disable")
    def disable_agent(
        request: Request,
        agent_id: UUID,
        command_id: Annotated[UUID, Form()],
        expected_version: Annotated[int, Form(ge=1)],
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = _check_write(tx, request, csrf_token, lock=True)
            apply_admin_command(
                tx, session, target_id=agent_id, command_id=command_id,
                expected_version=expected_version,
            )
        return RedirectResponse("/", 303)

    return app
