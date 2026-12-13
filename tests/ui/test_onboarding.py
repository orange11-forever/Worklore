"""An empty database, two new accounts and real, independent browser sessions."""

from secrets import token_urlsafe

import pytest
from playwright.sync_api import expect

from .conftest import serve


@pytest.fixture
def empty_server(fresh_dsn, monkeypatch):
    from worklore.app import create_app

    monkeypatch.setenv("WORKLORE_ALLOW_REGISTRATION", "true")
    with serve(create_app(dsn=fresh_dsn)) as url:
        yield url


def signup(page, url, login, display_name="小周"):
    password = token_urlsafe(24)
    page.goto(url)
    page.locator('a[href="/register"]').click()
    page.locator('[name="username"]').fill(login)
    page.locator('[name="display_name"]').fill(display_name)
    page.locator('[name="password"]').fill(password)
    page.locator('form[action="/accounts"] button').click()
    page.wait_for_url("**/?registered=1")
    page.locator('[name="username"]').fill(login)
    page.locator('[name="password"]').fill(password)
    page.locator('form[action="/session"] button').click()
    page.wait_for_url("**/organizations")
    expect(page.locator(".wl-sidebar")).not_to_contain_text("试点团队")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_long_duplicate_org_name_keeps_short_id_visible(empty_server, page):
    signup(page, empty_server, "duplicate-owner")
    name = "产品研发中心" * 10
    switcher = page.locator("[data-org-switcher]")
    for _ in range(2):
        page.goto(empty_server + "/organizations")
        page.locator("#org-name").fill(name)
        page.locator('form[action="/organizations"] button').click()
        page.wait_for_url("**/inbox")

    short_id = page.locator("body").get_attribute("data-org-id")[:8]
    assert switcher.locator(".wl-org-switcher__name").evaluate("el => el.scrollWidth > el.clientWidth")
    identifier = switcher.get_by_text(short_id, exact=True)
    expect(identifier).to_be_visible()
    assert identifier.evaluate("el => el.scrollWidth <= el.clientWidth && getComputedStyle(el).flexShrink === '0'")
    expect(switcher).to_have_attribute("title", f"{name} · {short_id} · 所有者")
    page.locator("[data-sidebar-collapse]").click()
    expect(identifier).to_be_hidden()


def test_new_team_invite_and_switch(empty_server, browser):
    workspace = browser.new_context(viewport={"width": 1280, "height": 820})
    mobile = browser.new_context(viewport={"width": 375, "height": 812}, is_mobile=True)
    try:
        owner = workspace.new_page()
        member = mobile.new_page()
        for p in (owner, member):
            p.set_default_timeout(6000)
        signup(owner, empty_server, "team-owner")
        signup(member, empty_server, "team-member")
        owner.locator("#org-name").fill("产品组")
        owner.locator('form[action="/organizations"] button').click()
        owner.wait_for_url("**/inbox")
        owner.locator('.wl-sidebar a[href="/invitations"]').click()
        owner.locator("#target-login").fill("team-member")
        owner.locator('form[action="/invitations"] button').click()
        code = owner.locator("#invite-token").input_value()
        owner.get_by_role("link", name="完成", exact=True).click()
        expect(owner.locator("#invite-token")).to_have_count(0)
        assert code not in owner.content()

        member.locator('main a[href="/invitations/accept"]').click()
        member.locator("#join-token").fill(code)
        member.locator('form[action="/invitations/accept"] button').click()
        member.wait_for_url("**/inbox")
        expect(member.locator("[data-org-switcher]")).to_contain_text("产品组")
        expect(member.locator('.wl-sidebar a[href="/invitations"]')).to_have_count(0)
        expect(member.locator(".wl-nav-empty")).to_be_attached()
        owner.reload()
        expect(owner.locator("#history-title").locator("..")).to_contain_text("已领取")

        # A second tab keeps an unsubmitted private draft while the first creates a team.
        stale = mobile.new_page()
        stale.goto(empty_server + "/private")
        stale.locator("#draft-goal").fill("仅在产品组填写")
        member.locator("[data-sidebar-toggle]").click()
        member.locator("[data-org-switcher]").click()
        member.locator('.wl-org-switcher a[href="/organizations"]').click()
        member.locator("#org-name").fill("研究组" + "X" * 80)
        member.locator('form[action="/organizations"] button').click()
        member.wait_for_url("**/inbox")
        expect(stale.locator("[data-stale-banner]")).to_be_visible()
        expect(stale.locator('form[action="/drafts"] button')).to_be_disabled()
        expect(member.locator('.wl-sidebar a[href="/invitations"]')).to_have_count(1)
        member.locator("[data-sidebar-toggle]").click()
        member.locator("[data-org-switcher]").click()
        assert member.evaluate("document.documentElement.scrollWidth <= innerWidth")
        member.locator('form[data-org-switch] button', has_text="产品组").click()
        expect(member.locator("[data-org-switcher]")).to_contain_text("产品组")
        expect(member.locator('.wl-sidebar a[href="/invitations"]')).to_have_count(0)
        expect(owner.locator("[data-stale-banner]")).to_be_hidden()
    finally:
        mobile.close()
        workspace.close()
