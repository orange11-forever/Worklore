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
