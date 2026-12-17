from playwright.sync_api import expect

from tests.goal_case import planned
from tests.test_goal_replan import propose, trigger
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


def test_owner_reviews_displaced_evidence(case, browser, workspace_server):
    s = planned(case)
    old = trigger(s, "inspect_ui", "界面列表默认隐藏一列")
    change = propose(s)
    with s.tx() as tx:
        replan.apply(tx, change, s.plan_id)
    page = browser.new_page(viewport={"width": 375, "height": 812})
    try:
        login(page, workspace_server, case, "lin")
        page.goto(workspace_server + s.goal_path)
        action = page.get_by_role("button", name="在当前计划中复核")
        expect(action).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        action.click()
        expect(action).to_have_count(0)
        expect(page.locator("#goal-plan")).to_contain_text("等待协调智能体调整计划")
        assert s.one("""SELECT count(*) n FROM goal_triggers g JOIN goal_triggers old
                        ON old.fingerprint=g.fingerprint AND old.source_id=g.source_id
                        WHERE old.id=%s AND g.state='pending'""", (old,))["n"] == 1
    finally:
        page.close()
