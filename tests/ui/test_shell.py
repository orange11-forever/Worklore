import asyncio
import re

from fastapi import Response

from .conftest import INLINE, fake_request, shell_factory
from worklore.ui.render import render
from worklore.ui.security import SECURITY_HEADERS, security_headers
from worklore.ui.shell import NavProject, OrgOption, theme_preference


def test_base_has_no_inline_code(page_html):
    assert not INLINE.search(page_html(shell_factory()))


def test_auth_template_has_no_inline_code(jinja):
    html = jinja.get_template("auth.html").render(
        request=fake_request(path="/"),
        theme="dark",
        csrf_token="csrf-auth-1",
    )
    assert not INLINE.search(html)
    assert '<html lang="zh-CN" data-theme="dark">' in html
    assert 'name="csrf-token" content="csrf-auth-1"' in html
    assert "wl-brand" in html


def test_theme_attribute(page_html):
    assert '<html lang="zh-CN" data-theme="dark"' in page_html(shell_factory(theme="dark"))


def test_body_hooks_and_csrf_meta(page_html):
    html = page_html(shell_factory(actor_id="act-9", csrf_token="tok-9", context_version=4))
    assert 'name="csrf-token" content="tok-9"' in html
    assert 'data-actor-id="act-9"' in html
    assert 'data-org-id="org-1"' in html
    assert 'data-context-version="4"' in html
    assert 'id="wl-live"' in html
    assert "data-stale-banner" in html
    assert 'id="wl-jump"' in html


def test_zero_org_hides_org_entries(page_html):
    html = page_html(shell_factory(org=None, orgs=(), projects=(), entries=frozenset()))
    assert 'href="/inbox"' not in html and "/projects/" not in html
    assert "还没有组织" in html and "创建组织" in html and "输入邀请码" in html


def test_org_switcher_lists_orgs_and_disables_non_active(page_html):
    active = OrgOption(id="org-a", name="甲组织", role="owner", status="active", pending=False)
    suspended = OrgOption(id="org-b", name="乙组织", role="member", status="suspended", pending=True)
    html = page_html(shell_factory(org=active, orgs=(active, suspended)))
    assert "data-org-switcher" in html
    assert "data-org-switch" in html
    assert 'value="org-a"' in html
    assert re.search(r'value="org-b"[^>]*disabled', html)


def test_entries_follow_view_data(page_html):
    member = page_html(shell_factory())
    owner = page_html(shell_factory(entries=frozenset({"inbox", "org.members", "org.agents", "org.settings"})))
    assert 'href="/org/settings"' not in member and 'href="/org/settings"' in owner


def test_current_entry_marked(page_html):
    html = page_html(shell_factory(current="private"))
    assert re.search(r'href="/private"[^>]*aria-current="page"', html)


def test_project_section_current_and_collapsible_keys(page_html):
    proj = NavProject(id="p42", name="核心平台", sections=("overview", "briefs", "tasks"))
    html = page_html(shell_factory(projects=(proj,), current="project:p42:briefs", project_roles=("owner",)))
    assert 'data-key="nav:org-1:p42"' in html
    assert re.search(r'href="/projects/p42/briefs"[^>]*aria-current="page"', html)
    assert "负责人" in html


def test_inbox_badge_and_empty_projects(page_html):
    assert ">2<" in page_html(shell_factory(inbox_count=2))
    assert "暂无可见项目" in page_html(shell_factory(projects=()))


def test_demo_banner(page_html):
    assert "演示数据" in page_html(shell_factory(demo=True))
    assert "演示数据" not in page_html(shell_factory(demo=False))


def test_theme_preference_cookie():
    assert theme_preference(fake_request(cookies={"wl_theme": "dark"})) == "dark"
    assert theme_preference(fake_request(cookies={"wl_theme": "light"})) == "light"
    assert theme_preference(fake_request(cookies={"wl_theme": "neon"})) == "system"
    assert theme_preference(fake_request()) == "system"


def test_partial_render_returns_block_only(jinja):
    full = render(fake_request(), jinja, "dev/_render_probe.html", {"shell": shell_factory()})
    part = render(
        fake_request(headers={"X-Worklore-Partial": "1"}),
        jinja,
        "dev/_render_probe.html",
        {"shell": shell_factory()},
    )
    assert "<html" in full.body.decode() and "<html" not in part.body.decode()
    assert "probe-main" in part.body.decode() and part.headers["vary"] == "X-Worklore-Partial"


def test_partial_render_supports_child_top_level_imports():
    import jinja2
    from fastapi.templating import Jinja2Templates
    from worklore.db import PACKAGE

    loader = jinja2.ChoiceLoader(
        [
            jinja2.DictLoader(
                {
                    "_import_probe.html": (
                        '{% extends "base.html" %}'
                        '{% from "components/status.html" import status_chip %}'
                        '{% block main %}{{ status_chip("ok", "4/4 通过") }}{% endblock %}'
                    )
                }
            ),
            jinja2.FileSystemLoader(PACKAGE / "templates"),
        ]
    )
    templates = Jinja2Templates(env=jinja2.Environment(loader=loader, autoescape=True))
    part = render(
        fake_request(headers={"X-Worklore-Partial": "1"}),
        templates,
        "_import_probe.html",
        {"shell": shell_factory()},
    )
    body = part.body.decode()
    assert "wl-chip--ok" in body and "4/4 通过" in body and "<html" not in body


def test_security_headers_middleware():
    async def ok_handler(_req):
        return Response("ok")

    page_res = asyncio.run(security_headers(fake_request(path="/inbox"), ok_handler))
    static_res = asyncio.run(security_headers(fake_request(path="/static/ui/worklore.css"), ok_handler))
    brand_res = asyncio.run(security_headers(fake_request(path="/brand/worklore-mark.svg"), ok_handler))

    assert page_res.headers["Cache-Control"] == "no-store"
    assert "Cache-Control" not in static_res.headers
    assert "Cache-Control" not in brand_res.headers
    for header_name, expected in SECURITY_HEADERS.items():
        assert page_res.headers[header_name] == expected
        assert static_res.headers[header_name] == expected
