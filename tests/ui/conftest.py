import re
from collections.abc import Callable
from contextlib import contextmanager

import pytest
from fastapi import Request
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from worklore.db import PACKAGE

INLINE = re.compile(r"\sstyle=|<script(?![^>]*\bsrc=)|\son[a-z]+=", re.IGNORECASE)


def fake_request(
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    path: str = "/inbox",
) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = []
    if cookies:
        cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_header.encode("latin-1")))
    if headers:
        for key, value in headers.items():
            raw_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": b"",
        "headers": raw_headers,
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


def shell_factory(**overrides):
    from worklore.ui.shell import NavProject, OrgOption, Shell

    default_org = OrgOption(
        id="org-1",
        name="产品研发组",
        role="member",
        status="active",
        pending=False,
    )
    default_project = NavProject(
        id="proj-1",
        name="任务看板试点",
        sections=("overview", "briefs", "tasks", "knowledge", "activity", "members"),
    )
    values = {
        "display_name": "韩青",
        "username": "hanqing",
        "actor_id": "actor-1",
        "csrf_token": "csrf-test-token",
        "theme": "system",
        "org": default_org,
        "orgs": (default_org,),
        "inbox_count": 0,
        "projects": (default_project,),
        "entries": frozenset({"inbox", "work", "private", "org.members", "org.agents"}),
        "current": "inbox",
        "project_roles": (),
        "demo": False,
        "context_version": 1,
    }
    values.update(overrides)
    if not isinstance(values["entries"], frozenset):
        values["entries"] = frozenset(values["entries"])
    return Shell(**values)


def person(
    display_name: str,
    username: str,
    kind: str = "human",
    owner_name: str | None = None,
    departed: bool = False,
) -> dict:
    return {
        "display_name": display_name,
        "username": username,
        "kind": kind,
        "owner_name": owner_name,
        "departed": departed,
    }


def candidate(
    id: str,
    display_name: str,
    disabled_reason: str | None = None,
    username: str = "user",
    kind: str = "human",
) -> dict:
    return {
        "id": id,
        "person": person(display_name, username, kind=kind),
        "disabled_reason": disabled_reason,
    }


@pytest.fixture
def jinja() -> Jinja2Templates:
    return Jinja2Templates(directory=PACKAGE / "templates")


@pytest.fixture
def page_html(jinja: Jinja2Templates) -> Callable[..., str]:
    def _render(shell) -> str:
        return jinja.get_template("dev/_render_probe.html").render(
            request=fake_request(),
            shell=shell,
        )

    return _render


@pytest.fixture
def macro(jinja: Jinja2Templates) -> Callable[..., str]:
    def _call(file: str, name: str, /, *args, **kwargs) -> str:
        module = jinja.env.get_template("components/" + file).module
        return str(getattr(module, name)(*args, **kwargs))

    return _call


@pytest.fixture
def all_macro_samples(macro: Callable[..., str]) -> list[str]:
    shell = shell_factory(inbox_count=3, project_roles=("owner", "reviewer"))
    zero_shell = shell_factory(org=None, orgs=(), projects=(), entries=frozenset())
    human = person("周宁", "zhouning")
    personal = person("整理助理", "helper", kind="personal", owner_name="周宁")
    agent = person("研发智能体", "dev-bot", kind="org_agent")
    departed_human = person("旧同事", "former", departed=True)

    return [
        macro("nav.html", "sidebar", shell),
        macro("nav.html", "sidebar", zero_shell),
        macro("nav.html", "org_switcher", shell),
        macro("nav.html", "org_switcher", zero_shell),
        macro("nav.html", "account_menu", shell),
        macro("identity.html", "avatar", human),
        macro("identity.html", "avatar", personal),
        macro("identity.html", "avatar", agent),
        macro("identity.html", "nameplate", human, disambiguate=True),
        macro("identity.html", "nameplate", personal),
        macro("identity.html", "nameplate", departed_human),
        macro("status.html", "status_chip", "ok", "4/4 通过"),
        macro("status.html", "status_chip", "bad", "3/4 退回"),
        macro("status.html", "status_chip", "warn", "已暂停"),
        macro("status.html", "status_chip", "human", "待你决定"),
        macro("status.html", "status_chip", "agent", "执行中"),
        macro("status.html", "status_chip", "neutral", "已归档"),
        macro("data.html", "mono_id", "WL-128", href="/briefs/b1"),
        macro("data.html", "mono_id", "a41c9e2"),
        macro("data.html", "kv_list", [("仓库", "task-board"), ("分支", "wl-128 → main")]),
        macro("data.html", "role_chips", ("owner", "reviewer")),
        macro("data.html", "role_chips", ("owner",), name="roles", choices=("owner", "reviewer")),
        macro("feedback.html", "empty_state", "没有需要你决定的事项"),
        macro("feedback.html", "empty_state", "组织里还没有其他成员", action={"label": "邀请成员", "href": "/org/members"}),
        macro("feedback.html", "banner", "warn", "演示数据 · 结果为预设"),
        macro("feedback.html", "banner", "bad", "部分交付", action={"label": "查看回执", "href": "#delivery"}),
        macro("forms.html", "command_fields", "csrf-1", 2, "cmd-1"),
        macro(
            "forms.html",
            "member_picker",
            "assignee",
            [
                candidate("m1", "周宁", username="zhouning"),
                candidate("m2", "周宁", disabled_reason="未加入项目", username="zhou-ning"),
            ],
            selected="m1",
            search_url="/members/search",
        ),
        macro(
            "evidence.html",
            "timeline",
            [
                {
                    "round": 1,
                    "time": "10:12",
                    "actor": agent,
                    "summary": "研发智能体提交 R1 → 交给测试",
                    "ref": "diff 3c02",
                    "status": {"state": "bad", "label": "3/4 退回"},
                    "notes": ["补充筛选条件说明"],
                }
            ],
        ),
        macro(
            "evidence.html",
            "diff_view",
            [
                {
                    "path": "src/board/filter.py",
                    "added": 2,
                    "removed": 1,
                    "lines": [
                        {"kind": "ctx", "old": 10, "new": 10, "text": "def apply_filter(query, owner):"},
                        {"kind": "del", "old": 11, "new": None, "text": "    return query.reset()"},
                        {"kind": "add", "old": None, "new": 11, "text": "    return query.by_owner(owner)"},
                    ],
                }
            ],
        ),
        macro(
            "evidence.html",
            "field_preview",
            [
                {"label": "目标", "value": "支持按负责人筛选任务", "shared": True},
                {"label": "私人备注", "value": "内部草稿秘密备注", "shared": False},
            ],
        ),
        macro(
            "evidence.html",
            "checklist",
            "checks",
            [
                {"id": "repo", "label": "目标仓库与分支", "href": "#repo", "checked": True},
                {"id": "scope", "label": "改动范围", "href": "#diff"},
            ],
        ),
    ]


@pytest.fixture
def dev_client() -> TestClient:
    from worklore.ui.dev import build_dev_app

    return TestClient(build_dev_app())


@contextmanager
def serve(app):
    import socket
    import threading
    import time

    import uvicorn

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]

    config = uvicorn.Config(app, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    while not server.started:
        if time.monotonic() > deadline:
            server.should_exit = True
            raise RuntimeError("Dev UI server did not start in time")
        time.sleep(0.05)

    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        sock.close()


@pytest.fixture(scope="session")
def live_server():
    from worklore.ui.dev import build_dev_app

    with serve(build_dev_app()) as url:
        yield url


@pytest.fixture
def workspace_server(case):
    with serve(case.app) as url:
        yield url


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        try:
            yield b
        finally:
            b.close()


@pytest.fixture
def context(browser):
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    try:
        yield ctx
    finally:
        ctx.close()


@pytest.fixture
def page(context):
    p = context.new_page()
    errors: list[str] = []
    p.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    p.on("pageerror", lambda exc: errors.append(str(exc)))
    p.errors = errors
    yield p
