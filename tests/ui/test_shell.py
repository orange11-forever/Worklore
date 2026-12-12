import asyncio
import re

from fastapi import Response

from worklore.ui.render import render
from worklore.ui.security import SECURITY_HEADERS, security_headers
from worklore.ui.shell import NavProject, OrgOption, theme_preference

from .conftest import INLINE, fake_request, shell_factory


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


def test_partial_render_multiline_comments_imports_and_inherited_blocks():
    import jinja2
    from fastapi.templating import Jinja2Templates

    from worklore.db import PACKAGE

    loader = jinja2.ChoiceLoader(
        [
            jinja2.DictLoader(
                {
                    "_layout_probe.html": (
                        '{% extends "base.html" %}\n'
                        '{% block breadcrumbs %}<span id="parent-crumb">项目 / WL-128</span>{% endblock %}\n'
                    ),
                    "_multiline_probe.html": (
                        "{# 页面说明：首行注释加多行导入 #}\n"
                        '{% from "components/status.html" import status_chip %}\n'
                        '{% from "components/data.html" import mono_id %}\n'
                        '{% extends "_layout_probe.html" %}\n'
                        '{% set brief_code = "WL-128" %}\n'
                        "{% block title %}{{ super() }} · 详情{% endblock %}\n"
                        "{% block main %}"
                        '<div id="multi-main">{{ mono_id(brief_code) }}{{ status_chip("ok", "4/4 通过") }}</div>'
                        "{% endblock %}\n"
                    ),
                    "_standalone_probe.html": (
                        "{# 无 extends 的独立局部模板 #}\n"
                        '{% from "components/status.html" import status_chip %}\n'
                        '{% block main %}{{ status_chip("warn", "已暂停") }}{% endblock %}\n'
                    ),
                }
            ),
            jinja2.FileSystemLoader(PACKAGE / "templates"),
        ]
    )
    templates = Jinja2Templates(env=jinja2.Environment(loader=loader, autoescape=True))
    partial_req = fake_request(headers={"X-Worklore-Partial": "1"})
    ctx = {"shell": shell_factory()}

    main_res = render(partial_req, templates, "_multiline_probe.html", ctx, block="main")
    main_html = main_res.body.decode()
    assert "WL-128" in main_html and "wl-mono-id" in main_html
    assert "wl-chip--ok" in main_html and "4/4 通过" in main_html
    assert "<html" not in main_html

    title_res = render(partial_req, templates, "_multiline_probe.html", ctx, block="title")
    assert title_res.body.decode() == "Worklore · 详情"

    crumb_res = render(partial_req, templates, "_multiline_probe.html", ctx, block="breadcrumbs")
    assert 'id="parent-crumb"' in crumb_res.body.decode()

    standalone_res = render(partial_req, templates, "_standalone_probe.html", {}, block="main")
    assert "wl-chip--warn" in standalone_res.body.decode() and "已暂停" in standalone_res.body.decode()


def test_partial_render_standalone_does_not_double_execute_or_run_other_blocks():
    import jinja2
    from fastapi.templating import Jinja2Templates

    from worklore.db import PACKAGE

    loader = jinja2.ChoiceLoader(
        [
            jinja2.DictLoader(
                {
                    "_standalone_counter.html": (
                        '{% from "components/status.html" import status_chip %}\n'
                        "{% block main %}"
                        '{{ counter() }}|{% for n in items %}[{{ n }}]{% endfor %}|{{ status_chip("ok", "通过") }}'
                        "{% endblock %}\n"
                    ),
                    "_standalone_earlier_block.html": (
                        "{% block header %}{{ unrequested() }}{% endblock %}\n"
                        "{% block main %}only-main{% endblock %}\n"
                    ),
                    "_standalone_wrapped.html": (
                        '<div class="standalone-wrapper">\n'
                        '{% from "components/status.html" import status_chip %}\n'
                        '{% set heading = "独立片段" %}\n'
                        '{% block main %}{{ heading }}|{{ status_chip("ok", "通过") }}{% endblock %}\n'
                        "</div>\n"
                    ),
                }
            ),
            jinja2.FileSystemLoader(PACKAGE / "templates"),
        ]
    )
    templates = Jinja2Templates(env=jinja2.Environment(loader=loader, autoescape=True))
    req = fake_request(headers={"X-Worklore-Partial": "1"})

    calls = 0

    def counter() -> str:
        nonlocal calls
        calls += 1
        return f"call#{calls}"

    res_a = render(
        req,
        templates,
        "_standalone_counter.html",
        {"counter": counter, "items": iter([1, 2, 3])},
        block="main",
    )
    body_a = res_a.body.decode()
    assert calls == 1
    assert "call#1|[1][2][3]|" in body_a
    assert "wl-chip--ok" in body_a

    def unrequested() -> str:
        raise AssertionError("unrequested earlier block was evaluated during partial render")

    res_b = render(req, templates, "_standalone_earlier_block.html", {"unrequested": unrequested}, block="main")
    assert res_b.body.decode() == "only-main"

    res_c = render(req, templates, "_standalone_wrapped.html", {}, block="main")
    body_c = res_c.body.decode()
    assert "独立片段|" in body_c and "wl-chip--ok" in body_c
    assert "standalone-wrapper" not in body_c


def _parse_css_rules_for_width(css_text: str, width: int) -> list[tuple[list[str], dict[str, str]]]:
    clean = re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)

    def _split_blocks(src: str) -> list[tuple[str, str]]:
        blocks: list[tuple[str, str]] = []
        i, n = 0, len(src)
        while i < n:
            brace = src.find("{", i)
            if brace == -1:
                break
            header = src[i:brace].strip()
            depth = 1
            j = brace + 1
            while j < n and depth > 0:
                if src[j] == "{":
                    depth += 1
                elif src[j] == "}":
                    depth -= 1
                j += 1
            blocks.append((header, src[brace + 1 : j - 1]))
            i = j
        return blocks

    def _media_matches(query: str) -> bool:
        if any(k in query for k in ("prefers-color-scheme", "prefers-reduced-motion", "pointer")):
            return False
        mins = [int(v) for v in re.findall(r"min-width:\s*(\d+)px", query)]
        maxs = [int(v) for v in re.findall(r"max-width:\s*(\d+)px", query)]
        return all(width >= m for m in mins) and all(width <= m for m in maxs)

    def _parse_decls(body: str) -> dict[str, str]:
        decls: dict[str, str] = {}
        for part in body.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                decls[k.strip()] = v.strip()
        return decls

    active: list[tuple[list[str], dict[str, str]]] = []
    for header, body in _split_blocks(clean):
        if header.startswith("@media"):
            if _media_matches(header):
                for inner_sel, inner_body in _split_blocks(body):
                    sels = [s.strip() for s in inner_sel.split(",") if s.strip()]
                    active.append((sels, _parse_decls(inner_body)))
        elif not header.startswith("@"):
            sels = [s.strip() for s in header.split(",") if s.strip()]
            active.append((sels, _parse_decls(body)))
    return active


def _cascade_prop(
    rules: list[tuple[list[str], dict[str, str]]],
    chain: list[set[str]],
    prop: str,
) -> str | None:
    atom_re = re.compile(r"\[[^\]]+\]|#[a-zA-Z0-9_-]+|\.[a-zA-Z0-9_-]+|[a-zA-Z0-9_-]+|\*")

    def _compound_matches(compound: str, node: set[str]) -> bool:
        atoms = atom_re.findall(compound)
        if not atoms:
            return False
        return all(a == "*" or a in node for a in atoms)

    def _selector_matches(sel: str) -> tuple[int, int, int] | None:
        if "::" in sel or ":hover" in sel or ":disabled" in sel or ":focus" in sel or ":not(" in sel:
            return None
        if "+" in sel or ">" in sel or "~" in sel:
            return None
        parts = sel.split()
        if not parts or not _compound_matches(parts[-1], chain[-1]):
            return None
        idx = len(chain) - 2
        for part in reversed(parts[:-1]):
            while idx >= 0 and not _compound_matches(part, chain[idx]):
                idx -= 1
            if idx < 0:
                return None
            idx -= 1
        ids = len(re.findall(r"#[a-zA-Z0-9_-]+", sel))
        cls_attrs = len(re.findall(r"\.[a-zA-Z0-9_-]+|\[[^\]]+\]", sel))
        no_attrs = re.sub(r"\[[^\]]+\]", "", sel)
        tags = len(re.findall(r"(?<![.#a-zA-Z0-9_-])[a-zA-Z][a-zA-Z0-9_-]*", no_attrs))
        return (ids, cls_attrs, tags)

    best_key: tuple[tuple[int, int, int], int] | None = None
    best_val: str | None = None
    for order, (sels, decls) in enumerate(rules):
        if prop not in decls:
            continue
        matched_specs = [sp for s in sels if (sp := _selector_matches(s)) is not None]
        if not matched_specs:
            continue
        key = (max(matched_specs), order)
        if best_key is None or key >= best_key:
            best_key = key
            best_val = decls[prop]
    return best_val


def test_responsive_sidebar_drawer_and_collapsed_menus():
    from worklore.db import PACKAGE

    css_text = (PACKAGE / "static" / "ui" / "worklore.css").read_text(encoding="utf-8")

    # 1. Desktop (1280px): .wl-sidebar stays 232px without overflow-x: hidden clipping popups;
    #    .wl-sidebar__body retains overflow-x: hidden; .wl-menu__panel has min-width & right: auto.
    desktop_rules = _parse_css_rules_for_width(css_text, 1280)
    sidebar_base = [d for sels, d in desktop_rules if ".wl-sidebar" in sels]
    assert sidebar_base and sidebar_base[-1].get("width") == "232px"
    assert all(d.get("overflow-x") != "hidden" and d.get("overflow") != "hidden" for d in sidebar_base)

    body_rules = [d for sels, d in desktop_rules if ".wl-sidebar__body" in sels]
    assert any(d.get("overflow-x") == "hidden" for d in body_rules)

    panel_rules = [d for sels, d in desktop_rules if ".wl-menu__panel" in sels]
    assert panel_rules
    panel_decls: dict[str, str] = {}
    for d in panel_rules:
        panel_decls.update(d)
    assert panel_decls.get("right") == "auto"
    assert "208px" in panel_decls.get("min-width", "") or "208px" in panel_decls.get("width", "")

    def _chains(root_attrs: set[str]) -> dict[str, list[set[str]]]:
        base = [{"html"} | root_attrs, {"div", ".wl-app"}, {"nav", ".wl-sidebar"}]
        top = [*base, {"div", ".wl-sidebar__top"}]
        brand = [*top, {"div", ".wl-sidebar__brand-row"}]
        switcher = [*brand, {"details", ".wl-menu", ".wl-org-switcher"}]
        sw_sum = [*switcher, {"summary", ".wl-org-switcher__summary"}]
        jump = [*top, {"button", ".wl-jump-btn"}]
        body = [*base, {"div", ".wl-sidebar__body"}]
        group = [*body, {"div", ".wl-nav-group"}]
        item = [*group, {"a", ".wl-nav-item"}]
        footer = [*base, {"div", ".wl-sidebar__footer"}]
        acct = [*footer, {"details", ".wl-menu", ".wl-account-menu"}]
        acct_sum = [*acct, {"summary", ".wl-account-menu__summary"}]
        return {
            "sidebar": base,
            "top": top,
            "footer": footer,
            "brand_row": brand,
            "org_switcher": switcher,
            "org_summary": sw_sum,
            "org_name": [*sw_sum, {"span", ".wl-org-switcher__name", ".wl-truncate"}],
            "org_role": [*sw_sum, {"span", ".wl-org-switcher__role"}],
            "jump_btn": jump,
            "jump_label": [*jump, {"span", ".wl-jump-btn__label"}],
            "jump_kbd": [*jump, {"kbd", ".wl-kbd"}],
            "nav_group": group,
            "nav_group_head": [*group, {"div", ".wl-nav-group__head"}],
            "nav_item": item,
            "nav_item_label": [*item, {"span", ".wl-nav-item__label", ".wl-truncate"}],
            "inbox_badge": [*item, {"span", ".wl-inbox-badge"}],
            "nav_project": [*group, {"details", ".wl-nav-project"}],
            "nav_empty": [*group, {"p", ".wl-nav-empty"}],
            "acct_summary": acct_sum,
            "acct_text": [*acct_sum, {"span", ".wl-account-menu__text"}],
            "acct_gear": [*acct_sum, {"svg", ".wl-icon", ".wl-account-menu__gear"}],
        }

    # 2. Mobile drawer (<= 640px, e.g. 390px): 960px & [data-sidebar="collapsed"] rules must NOT
    #    hide drawer labels/projects/gear or shrink .wl-sidebar to 56px.
    mobile_rules = _parse_css_rules_for_width(css_text, 390)
    mobile_dom = _chains({'[data-sidebar="open"]', '[data-sidebar="collapsed"]'})
    assert _cascade_prop(mobile_rules, mobile_dom["sidebar"], "width") == "232px"
    assert _cascade_prop(mobile_rules, mobile_dom["acct_text"], "display") == "flex"
    assert _cascade_prop(mobile_rules, mobile_dom["acct_gear"], "display") == "inline-block"
    assert _cascade_prop(mobile_rules, mobile_dom["nav_group_head"], "display") == "flex"
    for key in ("org_name", "org_role", "jump_label", "nav_item_label", "nav_project", "nav_empty"):
        assert _cascade_prop(mobile_rules, mobile_dom[key], "display") != "none", key

    # 3. Tablet icon-bar (641px-960px, e.g. 800px) & desktop [data-sidebar="collapsed"]:
    #    final cascaded values (after Section 4 component rules!) must hide text/gear/headers and
    #    apply compact 56px spacing so nothing overflows out of the 56px sidebar.
    tablet_rules = _parse_css_rules_for_width(css_text, 800)
    for label, rules, dom in (
        ("tablet-800", tablet_rules, _chains(set())),
        ("desktop-collapsed", desktop_rules, _chains({'[data-sidebar="collapsed"]'})),
    ):
        assert _cascade_prop(rules, dom["sidebar"], "width") == "56px", label
        assert _cascade_prop(rules, dom["brand_row"], "flex-direction") == "column", label
        assert _cascade_prop(rules, dom["top"], "padding") == "var(--space-2)", label
        assert _cascade_prop(rules, dom["footer"], "padding") == "var(--space-2)", label
        assert _cascade_prop(rules, dom["nav_group"], "padding") == "var(--space-2)", label
        assert _cascade_prop(rules, dom["org_summary"], "padding") == "0", label
        assert _cascade_prop(rules, dom["jump_btn"], "padding") == "0", label
        assert _cascade_prop(rules, dom["nav_item"], "padding") == "0", label
        assert _cascade_prop(rules, dom["inbox_badge"], "position") == "absolute", label
        assert _cascade_prop(rules, dom["inbox_badge"], "min-width") == "16px", label
        assert _cascade_prop(rules, dom["inbox_badge"], "height") == "16px", label
        assert _cascade_prop(rules, dom["inbox_badge"], "padding") == "0 var(--space-1)", label
        assert _cascade_prop(rules, dom["acct_summary"], "padding") == "var(--space-1) 0", label
        assert _cascade_prop(rules, dom["acct_summary"], "justify-content") == "center", label
        for hidden_key in (
            "org_name",
            "org_role",
            "jump_label",
            "jump_kbd",
            "nav_group_head",
            "nav_item_label",
            "nav_project",
            "nav_empty",
            "acct_text",
            "acct_gear",
        ):
            assert _cascade_prop(rules, dom[hidden_key], "display") == "none", (label, hidden_key)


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
