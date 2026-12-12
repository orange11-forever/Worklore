"""Exercise the real app, database and two independent cookie jars together."""

from playwright.sync_api import expect


def test_share_from_mobile_to_another_session(browser, workspace_server, case):
    desktop = browser.new_context(viewport={"width": 1280, "height": 860})
    mobile = browser.new_context(viewport={"width": 375, "height": 812}, is_mobile=True)
    try:
        owner, peer = mobile.new_page(), desktop.new_page()
        errors = []
        for page, username in ((owner, "chen"), (peer, "lin")):
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(workspace_server)
            page.get_by_label("账号").fill(username)
            page.get_by_label("密码", exact=True).fill(case.passwords[username])
            page.get_by_role("button", name="登录", exact=True).click()
            page.wait_for_url("**/inbox")
            if page is owner:
                page.get_by_role("button", name="打开导航").click()
            page.locator('.wl-sidebar a[href="/private"]').click()
            page.wait_for_url("**/private")

        value = "第一行\n" + "x" * 180 + "可见结尾"
        owner.locator("#draft-goal").fill(value)
        owner.locator("#draft-checks").fill("这段只允许助理读取")
        owner.locator("#draft-note").fill("仅作者知悉")
        owner.get_by_role("button", name="保存草稿").click()
        expect(owner.locator("#draft-title")).to_be_visible()
        assert peer.request.get(owner.url).status == 404

        owner.select_option("#grant-project", index=1)
        owner.locator('form[action="/grants"] input[value="checks"]').check()
        owner.get_by_role("button", name="保存委托").click()
        expect(owner.get_by_role("button", name="撤销委托")).to_be_visible()

        owner.select_option("#share-project", index=1)
        owner.locator('form[action*="share-preview"] input[value="goal"]').check()
        owner.get_by_role("button", name="预览分享").click()
        preview = owner.locator("#share-preview")
        expect(preview).to_be_visible()
        for private in ("仅作者知悉", "这段只允许助理读取"):
            expect(preview).not_to_contain_text(private)
        displayed = preview.locator(".wl-field-preview__val").first
        assert displayed.inner_text().strip() == value
        assert displayed.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert owner.evaluate("document.documentElement.scrollWidth <= innerWidth")
        preview.get_by_role("button", name="确认发布").click()
        expect(preview).to_have_count(0)
        owner.get_by_role("button", name="撤销委托").click()
        expect(owner.get_by_text("已撤销", exact=True)).to_be_visible()

        peer.reload()
        copied = peer.locator('section[aria-labelledby="shares-title"]')
        expect(copied).to_contain_text("可见结尾")
        for private in ("仅作者知悉", "这段只允许助理读取"):
            assert private not in peer.content()
        peer.locator("[data-account-menu]").click()
        peer.locator("[data-logout]").click()
        expect(peer.get_by_role("heading", name="登录工作空间")).to_be_visible()
        assert owner.reload().status == 200
        assert errors == []
    finally:
        mobile.close()
        desktop.close()
