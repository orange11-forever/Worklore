from playwright.sync_api import expect

from tests.goal_case import planned
from tests.test_goal_questions import ask
from tests.ui.test_briefs import login


def test_decision_only_for_owner(case, browser, workspace_server):
    s = planned(case)
    ask(s, target=None)
    owner, peer = browser.new_page(), browser.new_page()
    try:
        for page, who in ((owner, "lin"), (peer, "chen")):
            login(page, workspace_server, case, who)
            page.goto(workspace_server + "/inbox")
        expect(peer.get_by_text("澄清目标依据")).to_have_count(0)
        peer.goto(workspace_server + s.goal_path)
        expect(peer.get_by_label("决定理由")).to_have_count(0)
        owner.goto(workspace_server + s.goal_path)
        expect(owner.get_by_role("link", name="有 1 项需要你澄清")).to_be_visible()
        owner.get_by_role("link", name="有 1 项需要你澄清").click()
        expect(owner.get_by_label("决定理由")).to_be_in_viewport()
        owner.goto(workspace_server + "/inbox")
        owner.get_by_text("澄清目标依据").click()
        expect(owner.get_by_text("导出是否包含内部备注？")).to_be_visible()
        assert "PRIVATE-CANARY" not in owner.content()
        owner.get_by_label("决定理由").fill("只导出公开列")
        owner.get_by_role("button", name="提交决定").click()
        expect(owner.get_by_label("决定理由")).to_have_count(0)
        expect(owner.get_by_text("只导出公开列", exact=False)).to_be_visible()
    finally:
        owner.close()
        peer.close()
