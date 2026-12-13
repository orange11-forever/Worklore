from pathlib import Path

from playwright.sync_api import expect

from tests.workflow import Scenario


def login(page, url, case, user):
    page.goto(url)
    page.get_by_label("账号").fill(user)
    page.get_by_label("密码", exact=True).fill(case.passwords[user])
    page.get_by_role("button", name="登录", exact=True).click()
    page.wait_for_url("**/inbox")


def test_private_canary_and_confirmation(case, browser, workspace_server):
    s = Scenario(case)
    s.new()
    s.share()
    owner = browser.new_page(viewport={"width": 375, "height": 812})
    peer = browser.new_page()
    try:
        for page, user in ((owner, "lin"), (peer, "chen")):
            login(page, workspace_server, case, user)
            page.goto(workspace_server + s.path)
        owner.get_by_role("checkbox", name="公开需求", exact=False).press("Space")
        owner.get_by_role("button", name="整理基线").press("Enter")
        owner.get_by_role("button", name="确认基线").press("Enter")
        expect(owner.get_by_text("基线 V1", exact=True)).to_be_visible()
        peer.reload()
        expect(peer.get_by_text("基线 V1", exact=True)).to_be_visible()
        Path("var/evidence").mkdir(parents=True, exist_ok=True)
        for page, name in ((owner, "mobile"), (peer, "peer")):
            assert "PRIVATE-CANARY" not in page.content()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=f"var/evidence/baseline-{name}.png", full_page=True)
    finally:
        peer.close()
        owner.close()
