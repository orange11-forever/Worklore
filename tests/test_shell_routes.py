import re

INLINE = re.compile(r"\sstyle=|<script(?![^>]*\bsrc=)|\son[a-z]+=", re.IGNORECASE)


def only_project_id(case) -> str:
    with case.app.state.transaction() as tx:
        rows = tx.execute("SELECT id FROM projects").fetchall()
    assert len(rows) == 1
    return str(rows[0]["id"])


def test_home_redirects_to_inbox(case):
    assert case.login("lin").status_code == 303
    response = case.clients["lin"].get("/", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/inbox"


def test_inbox_shell_lists_projects(case):
    assert case.login("lin").status_code == 303
    assert case.login("guest").status_code == 303
    assert "产品研发试点" in case.home("lin").text
    assert "暂无可见项目" in case.home("guest").text


def test_pages_have_no_inline_code(case):
    assert case.login("lin").status_code == 303
    project_id = only_project_id(case)
    for path in ("/inbox", "/private", f"/projects/{project_id}", "/org/agents"):
        res = case.clients["lin"].get(path)
        assert res.status_code == 200, path
        assert not INLINE.search(res.text), path


def test_admin_entries_follow_role(case):
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    assert 'href="/org/agents"' in case.home("lin").text
    assert 'href="/org/agents"' not in case.home("chen").text
    assert case.clients["chen"].get("/org/agents").status_code == 404


def test_project_settings_only_for_admin(case):
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    assert case.login("guest").status_code == 303
    path = f"/projects/{only_project_id(case)}"
    assert f'action="{path}/limits"' in case.clients["lin"].get(path).text
    assert "/limits" not in case.clients["chen"].get(path).text
    guest_res = case.clients["guest"].get(path)
    assert guest_res.status_code == 404
    assert "产品研发试点" not in guest_res.text


def test_theme_cookie_renders_server_side(case):
    assert case.login("lin").status_code == 303
    case.clients["lin"].cookies.set("wl_theme", "dark")
    assert 'data-theme="dark"' in case.home("lin").text


def test_theme_fallback_rejects_open_redirect(case):
    assert case.login("lin").status_code == 303
    ok = case.clients["lin"].get("/preferences/theme?theme=dark&next=/private", follow_redirects=False)
    bad = case.clients["lin"].get("/preferences/theme?theme=dark&next=//evil.example", follow_redirects=False)
    abs_bad = case.clients["lin"].get("/preferences/theme?theme=dark&next=https://evil.example", follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/private"
    assert bad.status_code == 303 and bad.headers["location"] == "/inbox"
    assert abs_bad.status_code == 303 and abs_bad.headers["location"] == "/inbox"


def test_dev_ui_disabled_by_default(case):
    assert case.login("lin").status_code == 303
    assert case.clients["lin"].get("/dev/ui").status_code == 404


def test_dev_ui_enabled_with_env(monkeypatch, test_dsn):
    from fastapi.testclient import TestClient

    from worklore.app import create_app

    monkeypatch.setenv("WORKLORE_DEV_UI", "true")
    client = TestClient(create_app(dsn=test_dsn))
    assert client.get("/dev/ui").status_code == 200


def test_admin_posts_redirect_to_target_pages(case):
    from uuid import uuid4

    assert case.login("lin").status_code == 303
    project_id = only_project_id(case)
    with case.app.state.transaction() as tx:
        agent_id = tx.execute("SELECT id FROM actors WHERE slug = 'coordinator'").fetchone()["id"]
    limit_res = case.post(
        "lin",
        f"/projects/{project_id}/limits",
        command_id=str(uuid4()),
        expected_version=1,
        tool_call_limit=15,
    )
    assert limit_res.status_code == 303 and limit_res.headers["location"] == f"/projects/{project_id}"
    agent_res = case.post(
        "lin",
        f"/agents/{agent_id}/disable",
        command_id=str(uuid4()),
        expected_version=1,
    )
    assert agent_res.status_code == 303 and agent_res.headers["location"] == "/org/agents"


def test_theme_fallback_rejects_backslash_and_control_char_redirects(case):
    assert case.login("lin").status_code == 303
    for raw in ("/\\evil.example", "/%09/evil.example", "/%00/evil.example"):
        res = case.clients["lin"].get(f"/preferences/theme?theme=dark&next={raw}", follow_redirects=False)
        assert res.status_code == 303 and res.headers["location"] == "/inbox", raw


def test_theme_form_preserves_current_path_and_query(case):
    assert case.login("lin").status_code == 303
    priv = case.clients["lin"].get("/private?tab=drafts")
    assert priv.status_code == 200
    assert 'name="next" value="/private?tab=drafts"' in priv.text
    agents = case.clients["lin"].get("/org/agents")
    assert agents.status_code == 200
    assert 'name="next" value="/org/agents"' in agents.text


def test_pilot_menus_only_offer_implemented_routes(case):
    assert case.login("lin").status_code == 303
    html = case.home("lin").text
    for path in ("/account", "/organizations", "/invitations/accept", "/invitations", "/org/members", "/projects/new"):
        assert f'href="{path}"' in html
        assert case.clients["lin"].get(path).status_code == 200
    assert 'action="/session/organization"' in html
    assert 'href="/org/settings"' not in html
    assert 'href="/private"' in html and "试点团队" in html
    assert 'data-logout' in html and 'data-theme-menu' in html
    assert case.login("chen").status_code == 303
    member_home = case.home("chen").text
    assert 'href="/org/members"' in member_home
    assert 'href="/projects/new"' not in member_home and 'href="/invitations"' not in member_home
