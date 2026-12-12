import pytest


def test_no_console_or_csp_errors(page, live_server):
    page.goto(live_server + "/dev/ui")
    assert page.errors == []


def test_theme_menu_persists(page, live_server):
    page.goto(live_server + "/dev/ui/shell/single-member")
    page.click("[data-account-menu]")
    page.click("button[name=theme][value=dark]")
    assert page.get_attribute("html", "data-theme") == "dark"
    page.reload()
    assert page.get_attribute("html", "data-theme") == "dark"
    assert page.errors == []


def test_partial_swap_updates_url_and_focus(page, live_server):
    page.goto(live_server + "/dev/ui/fragment/1")
    page.click("a[data-swap][href$='/fragment/2']")
    page.wait_for_url("**/dev/ui/fragment/2")
    assert page.url.endswith("/dev/ui/fragment/2")
    assert "片段 2" in page.text_content("#fragment")
    assert page.evaluate("document.activeElement.closest('#fragment') !== null")
    page.go_back()
    page.wait_for_url("**/dev/ui/fragment/1")
    assert page.url.endswith("/dev/ui/fragment/1")
    assert "片段 1" in page.text_content("#fragment")
    assert page.errors == []


def test_works_without_javascript(browser, live_server):
    ctx = browser.new_context(java_script_enabled=False, viewport={"width": 1280, "height": 800})
    try:
        page = ctx.new_page()
        page.goto(live_server + "/dev/ui/fragment/1")
        page.click("a[href$='/fragment/2']")
        assert page.url.endswith("/dev/ui/fragment/2")
        assert "片段 2" in page.text_content("#fragment")
    finally:
        ctx.close()


def test_ctrl_k_and_shortcut_guard(page, live_server):
    page.goto(live_server + "/dev/ui/shell/single-member")
    page.keyboard.press("Control+k")
    assert page.is_visible("#wl-jump")
    page.keyboard.type("gi")
    assert page.url.endswith("/dev/ui/shell/single-member")
    page.keyboard.press("Escape")
    assert not page.is_visible("#wl-jump")
    assert page.errors == []


def test_other_tab_goes_stale_after_org_switch(context, live_server):
    a, b = context.new_page(), context.new_page()
    for p in (a, b):
        p.goto(live_server + "/dev/ui/shell/multi-owner")
    a.click("[data-org-switcher]")
    a.click("form[data-org-switch] button >> nth=1")
    b.wait_for_selector("[data-stale-banner]:not([hidden])")
    assert b.eval_on_selector_all("[data-write]", "els => els.length > 0 && els.every(e => e.disabled)")


def test_double_submit_sends_once(page, live_server):
    page.goto(live_server + "/dev/ui/form")
    page.dblclick("form[data-guard] [type=submit]")
    page.wait_for_load_state("networkidle")
    assert page.text_content("[data-submit-count]") == "1"
    assert page.errors == []


def test_long_names_do_not_widen_sidebar(page, live_server):
    page.goto(live_server + "/dev/ui/shell/long-names")
    assert page.eval_on_selector(".wl-sidebar", "e => e.getBoundingClientRect().width") == 232


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_gallery_screenshots(page, live_server, theme):
    page.goto(f"{live_server}/dev/ui?theme={theme}")
    page.screenshot(path=f"test-results/ui-gallery-{theme}.png", full_page=True)
    assert page.errors == []


@pytest.mark.parametrize(("width", "mobile", "collapse"), [
    (375, True, False),
    (768, False, False),
    (1200, False, True),
])
def test_only_usable_sidebar_controls_appear(page, live_server, width, mobile, collapse):
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(live_server + "/dev/ui/shell/single-member")
    assert page.locator("[data-sidebar-toggle]").is_visible() == mobile
    assert page.locator("[data-sidebar-collapse]").is_visible() == collapse


def test_sidebar_drawer_mobile_and_collapse_desktop(browser, live_server):
    mobile_ctx = browser.new_context(viewport={"width": 390, "height": 800})
    try:
        mp = mobile_ctx.new_page()
        mp.goto(live_server + "/dev/ui/shell/single-member")
        assert mp.locator("[data-sidebar-toggle]").is_visible()
        mp.click("[data-sidebar-toggle]")
        assert mp.get_attribute("html", "data-sidebar") == "open"
        box = mp.locator(".wl-sidebar").bounding_box()
        assert box is not None and box["x"] == 0 and box["width"] == 232
        mp.keyboard.press("Escape")
        assert mp.get_attribute("html", "data-sidebar") != "open"
    finally:
        mobile_ctx.close()

    desk_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    try:
        dp = desk_ctx.new_page()
        dp.goto(live_server + "/dev/ui/shell/single-member")
        dp.click("[data-sidebar-collapse]")
        assert dp.get_attribute("html", "data-sidebar") == "collapsed"
        assert dp.eval_on_selector(".wl-sidebar", "e => e.getBoundingClientRect().width") == 56
        dp.reload()
        assert dp.get_attribute("html", "data-sidebar") == "collapsed"
        dp.click("[data-sidebar-collapse]")
        assert dp.get_attribute("html", "data-sidebar") != "collapsed"
        assert dp.eval_on_selector(".wl-sidebar", "e => e.getBoundingClientRect().width") == 232
    finally:
        desk_ctx.close()


def test_ctrl_k_arrow_selection_is_visibly_highlighted(page, live_server):
    page.goto(live_server + "/dev/ui/shell/single-member")
    page.keyboard.press("Control+k")
    page.keyboard.press("ArrowDown")
    colors = page.evaluate(
        """() => {
            const opts = Array.from(document.querySelectorAll('#wl-jump button[role="option"]'));
            const sel = opts.find(o => o.getAttribute('aria-selected') === 'true');
            const unsel = opts.find(o => o.getAttribute('aria-selected') === 'false');
            return [getComputedStyle(sel).backgroundColor, getComputedStyle(unsel).backgroundColor];
        }"""
    )
    assert colors[0] != colors[1]


def test_partial_swap_validates_partial_and_preserves_stale_lock(context, live_server):
    p = context.new_page()
    p.goto(live_server + "/dev/ui/fragment/1")
    # 1. Hash-only navigation + back must NOT reload the page
    p.evaluate("window.__wlAlive = 1; location.hash = '#top';")
    p.go_back()
    assert p.evaluate("window.__wlAlive") == 1

    # 2. Full HTML response without Vary: X-Worklore-Partial must fall back to full navigation, never nest <html>
    p.evaluate("window.worklore.swap('/dev/ui/shell/single-member', '#fragment')")
    p.wait_for_url("**/dev/ui/shell/single-member")
    assert p.locator("#fragment html").count() == 0

    # 3. Stale-tab [data-write] lock must survive form[data-swap] completion
    p2 = context.new_page()
    p2.goto(live_server + "/dev/ui/fragment/1")
    p2.evaluate(
        """() => {
            const f = document.createElement('form');
            f.action = '/dev/ui/fragment/2';
            f.method = 'get';
            f.dataset.swap = '#fragment';
            const b = document.createElement('button');
            b.type = 'submit';
            b.dataset.write = '';
            b.id = 'stale-swap-btn';
            f.appendChild(b);
            document.body.appendChild(f);
        }"""
    )
    other = context.new_page()
    other.goto(live_server + "/dev/ui/shell/multi-owner")
    other.click("[data-org-switcher]")
    other.click("form[data-org-switch] button >> nth=1")
    p2.wait_for_selector("[data-stale-banner]:not([hidden])")
    assert p2.is_disabled("#stale-swap-btn")


def test_g_shortcuts_follow_sidebar_entries_and_ignore_inputs(page, live_server):
    # Zero-org page has no /inbox link in sidebar -> g i must NOT navigate
    page.goto(live_server + "/dev/ui/shell/zero")
    page.keyboard.press("g")
    page.keyboard.press("i")
    page.wait_for_timeout(150)
    assert page.url.endswith("/dev/ui/shell/zero")

    # Typing "gi" inside a normal <input> must NOT navigate even when /inbox is in sidebar
    page.goto(live_server + "/dev/ui")
    search = page.locator(".wl-member-picker__search").first
    search.click()
    page.keyboard.type("gi")
    page.wait_for_timeout(150)
    assert page.url.endswith("/dev/ui")


def test_org_switch_ignores_same_org_broadcast(context, live_server):
    a, b = context.new_page(), context.new_page()
    for p in (a, b):
        p.goto(live_server + "/dev/ui/shell/multi-owner")
    # Clicking the CURRENT org (nth=0) must NOT mark other tab stale
    a.click("[data-org-switcher]")
    a.click("form[data-org-switch] button >> nth=0")
    b.wait_for_timeout(250)
    assert not b.is_visible("[data-stale-banner]")
    assert b.eval_on_selector_all("[data-write]", "els => els.length > 0 && els.every(e => !e.disabled)")
