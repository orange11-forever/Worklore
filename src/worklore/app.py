import os
from functools import partial
from secrets import token_urlsafe
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from worklore.agents.personal import register_personal_routes
from worklore.agents.ports import ModelPort
from worklore.agents.providers import ChatCompletionsModel
from worklore.agents.registry import register_agent_routes
from worklore.briefs.sharing import register_sharing
from worklore.db import PACKAGE, ROOT, database_url, transaction
from worklore.delivery.routes import register_reviews, review_inbox
from worklore.development import routes as development
from worklore.goals.decisions import inbox as goal_inbox
from worklore.goals.routes import register_goal_routes
from worklore.identity.admin import apply_admin_command, can_set_limit
from worklore.identity.policy import PolicyDenied
from worklore.identity.profile import (
    allow_attempt,
    register_account_routes,
    registration_enabled,
)
from worklore.identity.session import (
    LOGIN_AGE,
    LOGIN_COOKIE,
    SESSION_AGE,
    SESSION_COOKIE,
    check_account_write,
    check_org_write,
    close_session,
    find_account_session,
    find_session,
    lock_organization,
    matches_csrf,
    open_session,
)
from worklore.knowledge.routes import register_knowledge
from worklore.organizations.invitations import register_invitation_routes
from worklore.organizations.members import register_member_routes
from worklore.organizations.workspaces import register_workspace_routes
from worklore.projects.access import register_project_routes, require_capability
from worklore.sources.routes import register_source_routes
from worklore.tasks.routes import inbox, project_work, register_workflow
from worklore.ui.context import build_shell
from worklore.ui.dev import register_dev_ui
from worklore.ui.render import render
from worklore.ui.security import security_headers
from worklore.ui.shell import THEME_COOKIE, theme_preference
from worklore.verification.routes import register_verification, verification_inbox

_VALID_THEMES = {"light", "dark", "system"}


async def _read_context(request: Request) -> None:
    # FastAPI caches the parsed form on the route's request. Authorization and
    # the version comparison happen together under the database session lock.
    if request.method == "POST":
        value = (await request.form()).get("context_version")
    elif request.method == "DELETE":
        value = request.headers.get("X-Context-Version")
    else:
        return
    if value is not None and (not isinstance(value, str) or not value.isascii()
                              or not value.isdecimal() or len(value) > 19):
        raise HTTPException(422, "组织版本无效，请刷新后重试")
    request.state.context_version = int(value) if value is not None else None


def _safe_next(path: str | None) -> str:
    if not path or not path.startswith("/") or path.startswith("//"):
        return "/inbox"
    if "\\" in path or any(ord(c) < 0x20 or ord(c) == 0x7F for c in path):
        return "/inbox"
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc:
        return "/inbox"
    return path


def create_app(*, dsn: str | None = None, model: ModelPort | None = None) -> FastAPI:
    app = FastAPI(title="Worklore", docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(_read_context)])
    app.state.transaction = partial(transaction, dsn or database_url())
    app.state.model = model if model is not None else ChatCompletionsModel()
    secure_cookies = os.getenv("WORKLORE_SECURE_COOKIES", "false").lower() == "true"
    cookie_options = {"httponly": True, "secure": secure_cookies, "samesite": "lax", "path": "/"}
    templates = Jinja2Templates(directory=PACKAGE / "templates")
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), name="static")
    brand = PACKAGE / "static" / "brand"
    app.mount("/brand", StaticFiles(directory=brand if brand.is_dir() else ROOT / "docs" / "brand"))
    app.middleware("http")(security_headers)

    @app.exception_handler(HTTPException)
    async def rejected(request: Request, exc: HTTPException):
        if "text/html" in request.headers.get("accept", "") and exc.status_code in (401, 403, 404, 409, 422, 429):
            return templates.TemplateResponse(
                request, "request_error.html",
                {"message": exc.detail, "theme": theme_preference(request)},
                status_code=exc.status_code, headers=exc.headers,
            )
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError):
        # Validation errors can contain original passwords, invite codes or private notes.
        message = "请检查填写的内容，刷新页面后重试。"
        if "text/html" in request.headers.get("accept", ""):
            return await rejected(request, HTTPException(422, message))
        return JSONResponse({"detail": message}, status_code=422)

    def login_page(request: Request, error: str = "", status: int = 401):
        token = token_urlsafe(32)
        response = templates.TemplateResponse(
            request,
            "login.html",
            {"csrf_token": token, "error": error, "theme": theme_preference(request),
             "registration_enabled": registration_enabled(),
             "registered": request.query_params.get("registered") == "1",
             "password_changed": request.query_params.get("password_changed") == "1"},
            status_code=status,
        )
        response.set_cookie(LOGIN_COOKIE, token, max_age=LOGIN_AGE, **cookie_options)
        return response

    @app.get("/")
    def home(request: Request):
        with app.state.transaction() as tx:
            session = find_account_session(tx, request.cookies.get(SESSION_COOKIE))
        if session is None:
            return login_page(request)
        return RedirectResponse("/inbox" if session.actor else "/organizations", 303)

    @app.get("/inbox")
    def inbox_page(request: Request):
        with app.state.transaction() as tx:
            current = find_session(tx, request.cookies.get(SESSION_COOKIE))
            if not current:
                return RedirectResponse("/", 303)
            lock_organization(tx, current.actor.org_id)
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if session is None or session.actor != current.actor:
                return RedirectResponse("/", 303)
            shell = build_shell(tx, request, session, current="inbox")
            items = inbox(tx, session.actor)
            items += verification_inbox(tx, session.actor)
            items += review_inbox(tx, session.actor)
            items += goal_inbox(tx, session.actor)
            items += development.service.inbox(tx,session.actor)
        return render(request, templates, "inbox.html", {"shell": shell, "items": items})

    # Register /projects/new before the dynamic UUID route.
    register_project_routes(app, templates)

    @app.get("/projects/{project_id}")
    def project_page(request: Request, project_id: UUID):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if session is None:
                return RedirectResponse("/", 303)
            actor = session.actor
            try:
                project = require_capability(tx, actor, project_id, "view")
            except PolicyDenied as exc:
                if exc.status_code != 404:
                    raise
                shell = build_shell(tx, request, session, current="inbox")
                return render(request, templates, "unavailable.html", {"shell": shell}, status_code=404)
            shell = build_shell(tx, request, session, current=f"project:{project_id}:overview", project_id=project_id)
            work = project_work(tx, actor, project)
        return render(
            request,
            templates,
            "project.html",
            {
                "shell": shell,
                "project": project,
                "can_manage": can_set_limit(session, project),
                **work,
                "uuid4": uuid4,
            },
        )

    register_agent_routes(app, templates)
    register_source_routes(app, templates)
    register_goal_routes(app, templates)
    development.register(app)
    register_workflow(app, templates)
    register_verification(app, templates)
    register_reviews(app, templates)
    register_knowledge(app, templates)

    @app.get("/preferences/theme")
    def theme_fallback(theme: str = "system", next: str | None = None):
        chosen = theme if theme in _VALID_THEMES else "system"
        response = RedirectResponse(_safe_next(next), 303)
        response.set_cookie(
            THEME_COOKIE,
            chosen,
            max_age=31536000,
            httponly=False,
            secure=secure_cookies,
            samesite="lax",
            path="/",
        )
        return response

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
            if not allow_attempt(tx, request, username, "login"):
                return login_page(request, "登录尝试过于频繁，请稍后再试", 429)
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
            check_account_write(tx, request, x_csrf_token)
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
            session = check_org_write(tx, request, csrf_token)
            apply_admin_command(
                tx, session, target_id=project_id, command_id=command_id,
                expected_version=expected_version, tool_call_limit=tool_call_limit,
            )
        return RedirectResponse(f"/projects/{project_id}", 303)

    @app.post("/agents/{agent_id}/disable")
    def disable_agent(
        request: Request,
        agent_id: UUID,
        command_id: Annotated[UUID, Form()],
        expected_version: Annotated[int, Form(ge=1)],
        csrf_token: Annotated[str | None, Form()] = None,
    ):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            apply_admin_command(
                tx, session, target_id=agent_id, command_id=command_id,
                expected_version=expected_version,
            )
        return RedirectResponse("/org/agents", 303)

    register_account_routes(app, templates, cookie_options)
    register_workspace_routes(app, templates)
    register_invitation_routes(app, templates)
    register_member_routes(app, templates)
    register_sharing(app, templates)
    register_personal_routes(app)
    if os.getenv("WORKLORE_DEV_UI", "false").lower() == "true":
        register_dev_ui(app, templates)
    return app
