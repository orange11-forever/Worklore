import pytest
from playwright.sync_api import expect

from tests.test_approval import ReviewCase
from tests.ui.test_briefs import login

pytestmark = pytest.mark.usefixtures("runner_image")


def test_review_from_inbox(case, monkeypatch, tmp_path, browser, workspace_server):
    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    owner, peer = browser.new_page(), browser.new_page()
    try:
        login(owner, workspace_server, case, "lin")
        owner.goto(workspace_server + f"/tasks/{s.task('verify')['id']}")
        owner.get_by_role("button", name="发起审核", exact=True).click()
        owner.wait_for_url("**/reviews/*")
        expect(owner.get_by_role("button", name="批准", exact=True)).to_have_count(0)
        login(peer, workspace_server, case, "chen")
        peer.get_by_role("link", name="WL-128 · 审核交付").click()
        expect(peer).to_have_url(owner.url)
        snapshot = s.one("SELECT * FROM snapshots")
        for text in ("林悦", "陈舟", "项目协调智能体", "local/task-board/", "wl-128-filter", "main",
                     snapshot["commit_sha"], snapshot["base_sha"], "filter.mjs", "owner.test.mjs",
                     "4/4", s.report["steps"], s.answers["notes"]["summary"]):
            expect(peer.locator("main")).to_contain_text(text)
        assert "PRIVATE-CANARY" not in peer.content()
        peer.get_by_label("退回或拒绝的原因").fill("补充演示步骤")
        peer.get_by_role("button", name="退回", exact=True).click()
        expect(peer.get_by_text("已退回", exact=True)).to_be_visible()
        owner.goto(workspace_server + f"/tasks/{s.task('deliver')['id']}")
        expect(owner.locator("main")).to_contain_text("补充演示步骤")
        s.answers["notes"] = {"summary": "按负责人筛选，再清除。"}
        owner.get_by_role("button", name="重新申请审核", exact=True).click()
        owner.wait_for_url("**/reviews/*")
        peer.goto(workspace_server + "/inbox")
        peer.get_by_role("link", name="WL-128 · 审核交付").click()
        expect(peer.locator("main")).to_contain_text(s.answers["notes"]["summary"])
        checks = peer.get_by_role("checkbox")
        expect(checks).to_have_count(4)
        peer.set_viewport_size({"width":375,"height":812})
        expect(peer.get_by_text("请在更宽的屏幕上完成审批")).to_be_visible()
        expect(checks.first).not_to_be_visible()
        assert peer.evaluate("document.documentElement.scrollWidth <= innerWidth")
        peer.set_viewport_size({"width":1280,"height":860})
        expect(peer.get_by_role("button", name="批准（还剩 4 项）")).to_be_disabled()
        for item in checks.all():
            item.check()
        peer.get_by_role("button", name="批准", exact=True).click()
        expect(peer.get_by_role("dialog", name="确认批准")).to_be_visible()
        peer.get_by_role("button", name="确认批准", exact=True).click()
        expect(peer.get_by_text("已批准，待交付", exact=True)).to_be_visible()
        assert s.task("deliver")["state"] == "approved"
        assert s.one("SELECT count(*) n FROM review_decisions")["n"] == 2
    finally:
        peer.close()
        owner.close()
