from playwright.sync_api import expect

from tests.goal_case import planned
from tests.test_goal_replan import propose
from tests.ui.test_briefs import login
from worklore.goals import replan


def test_goal_history(case, browser, workspace_server):
    s = planned(case)
    change = propose(s)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
    page = browser.new_page(viewport={"width": 375, "height": 812})
    try:
        login(page, workspace_server, case, "lin")
        page.goto(workspace_server + s.goal_path)
        panel = page.locator("#goal-history")
        expect(panel).to_contain_text("V1 → V2")
        expect(panel).to_contain_text("保留 inspect_ui")
        expect(panel).to_contain_text("实际匹配32条")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()
