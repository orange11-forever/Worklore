from playwright.sync_api import expect

from tests.remote_case import Remote
from tests.test_development import drain, green, job, prepare
from tests.ui.test_briefs import login


def test_project_owner_and_reviewer_follow_same_pr(case, tmp_path, monkeypatch, browser, workspace_server):
    gh = Remote(monkeypatch)
    s = prepare(case, tmp_path, monkeypatch, remote=gh.bind)
    monkeypatch.setattr("worklore.development.checks.run", green)
    owner = browser.new_page(viewport={"width": 1280, "height": 880})
    peer = browser.new_page()
    try:
        for page, user in ((owner, "lin"), (peer, "chen")):
            login(page, workspace_server, case, user)
        owner.goto(workspace_server + s.goal_path)
        panel = owner.locator("#development")
        panel.get_by_label("交付终点").select_option("github")
        panel.locator('[name="branch"]').fill(gh.branch)
        panel.get_by_role("button", name="授权本版开发").click()
        expect(panel).to_contain_text("实现中")
        drain(s)
        owner.reload()
        panel.get_by_label("PR 标题").fill("核对匹配数量")
        panel.get_by_label("PR 正文").fill("新增回归用例。")
        panel.get_by_label("我已核对每项验收与用例覆盖").check()
        panel.get_by_role("button", name="申请交付此提交").click()
        expect(panel).to_contain_text("待审核")
        assert not gh.writes
        peer.reload()
        peer.get_by_role("link", name="审核开发交付").click()
        review = peer.locator("#development")
        expect(review).to_contain_text("核对匹配数量")
        expect(review).to_contain_text(job(s)["candidate"])
        review.get_by_role("button", name="批准推送分支并创建 PR").click()
        expect(review).to_contain_text("交付中")
        drain(s)
        owner.reload()
        expect(panel.get_by_role("link", name="PR #41")).to_have_attribute("href", gh.pull["html_url"])
        gh.checks = [gh.check("failure")]
        panel.get_by_role("button", name="同步 PR 反馈").click()
        expect(panel).to_contain_text("下次同步")
        drain(s)
        owner.reload()
        expect(panel).to_contain_text("CI 未通过")
        panel.get_by_text("项目摘要", exact=True).click()
        panel.get_by_role("button", name="向项目成员分享此摘要").click()
        expect(panel).to_contain_text("已分享")
        owner.set_viewport_size({"width": 390, "height": 844})
        assert owner.evaluate("document.documentElement.scrollWidth <= innerWidth")
        peer.goto(workspace_server + s.start)
        expect(peer.locator("#development-summaries")).to_contain_text("CI 未通过")
    finally:
        owner.close()
        peer.close()
