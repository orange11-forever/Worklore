from playwright.sync_api import expect

from tests.goal_case import configure
from tests.ui.test_briefs import login
from tests.workflow import Scenario


def test_goal_from_share_and_confirm(case, browser, workspace_server):
    s = configure(Scenario(case))
    s.share("报名 32 人")
    owner = browser.new_page(viewport={"width": 375, "height": 812})
    peer = browser.new_page()
    try:
        for page, who in ((owner, "lin"), (peer, "chen")):
            login(page, workspace_server, case, who)
        owner.goto(workspace_server + s.path)
        owner.get_by_role("link", name="项目目标", exact=True).click()
        owner.get_by_label("需求或问题").fill("导出报名名单")
        owner.get_by_role("checkbox", name="报名 32 人", exact=False).check()
        owner.get_by_role("button", name="分析目标").click()
        expect(owner.get_by_role("heading", name="待确认目标")).to_be_visible()
        assert "PRIVATE-CANARY" not in owner.content()
        assert owner.evaluate("document.documentElement.scrollWidth <= innerWidth")
        owner.get_by_role("button", name="确认目标").click()
        expect(owner.get_by_text("已确认 · V1", exact=True)).to_be_visible()
        peer.goto(owner.url)
        expect(peer.get_by_text("已确认 · V1", exact=True)).to_be_visible()
        expect(peer.get_by_role("button", name="确认目标")).to_have_count(0)
        assert not s.one("SELECT 1 FROM tasks")
    finally:
        owner.close()
        peer.close()
