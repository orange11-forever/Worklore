from playwright.sync_api import expect

from tests.goal_case import confirmed
from tests.test_goal_dispatch import configure_work
from tests.ui.test_briefs import login
from worklore.worker import run_once


def test_manager_launches_read_only_plan(case, browser, workspace_server):
    s = configure_work(confirmed(case))
    page = browser.new_page(viewport={"width": 1280, "height": 860})
    try:
        login(page, workspace_server, case, "lin")
        page.goto(workspace_server + s.goal_path)
        page.get_by_role("button", name="生成计划并启动调查").click()
        panel = page.locator("#goal-plan")
        expect(panel).to_contain_text("协作计划 V1")
        expect(panel.locator("article")).to_have_count(4)
        assert panel.locator("article[data-state=ready]").count() == 2
        item = panel.locator("article[data-state=ready]").first
        item.get_by_text("管理任务", exact=True).click()
        item.get_by_label("操作理由").fill("待确认资料")
        item.get_by_role("button", name="暂停").click()
        expect(panel.locator("article[data-state=paused]")).to_have_count(1)
        assert run_once(s.tx, s)
        page.reload()
        paused = panel.locator("article[data-state=paused]")
        paused.get_by_text("管理任务", exact=True).click()
        paused.get_by_label("操作理由").fill("可以继续")
        paused.get_by_role("button", name="恢复").click()
        expect(panel.locator("article[data-state=paused]")).to_have_count(0)
        for _ in range(3):
            assert run_once(s.tx, s)
        page.reload()
        expect(panel).to_contain_text("影响分析已独立核对")
        assert not s.one("SELECT 1 FROM deliveries")
        page.set_viewport_size({"width": 375, "height": 812})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()
