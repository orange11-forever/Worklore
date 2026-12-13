from playwright.sync_api import expect

from tests.ui.test_briefs import login
from tests.workflow import Scenario


def test_owner_controls_only_current_task(case, page, workspace_server):
    s = Scenario(case)
    s.baseline()
    s.plan()
    row = s.one("SELECT * FROM tasks WHERE kind='implement'")
    path = f"/tasks/{row['id']}/control"
    assert s.post(path, "chen", action="budget", limit=1, reason="尝试修改").status_code == 403
    assert s.post(path, "guest", action="pause", reason="越权").status_code == 404
    login(page, workspace_server, case, "lin")
    page.goto(workspace_server + f"/tasks/{row['id']}")
    for button, state in [("暂停执行", "已暂停"), ("恢复执行", "可接手"), ("取消任务", "已取消")]:
        page.get_by_label("操作原因").fill("任务范围调整")
        page.get_by_role("button", name=button, exact=True).click()
        expect(page.locator(".wl-chip__label").filter(has_text=state).first).to_be_visible()
    assert s.post(path, action="resume", reason="旧表单").status_code == 409
    assert s.one("SELECT state FROM tasks WHERE kind='implement'")["state"] == "cancelled"
    assert s.one("SELECT state FROM tasks WHERE kind='prepare_checks'")["state"] == "ready"
