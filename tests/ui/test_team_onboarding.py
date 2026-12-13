"""Exercise only public routes, including when a historical team exists."""

from contextlib import ExitStack
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from .conftest import serve
from .test_onboarding import signup


@pytest.fixture
def team_sessions(fresh_workspace, browser):
    with serve(fresh_workspace) as url, ExitStack() as pages:
        errors = []

        def join_browser(login, display_name, width=1280):
            page = browser.new_page(base_url=url, viewport={"width": width, "height": 860})
            pages.callback(page.close)
            page.set_default_timeout(7000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            signup(page, url, login, display_name)
            return page

        yield join_browser
        assert not errors


def create_org(page, name):
    page.goto("/organizations")
    page.locator("#org-name").fill(name)
    page.locator('form[action="/organizations"] button').click()
    page.wait_for_url("**/inbox")
    return page.locator("body").get_attribute("data-org-id")


def new_project(page, name):
    page.locator('.wl-sidebar a[href="/projects/new"]').click()
    form = page.locator('form[action="/projects"]')
    form.locator('[name="name"]').fill(name)
    form.locator('button[type="submit"]').click()
    page.wait_for_url("**/projects/*/members")
    return urlsplit(page.url).path.removesuffix("/members")


def invite(owner, member, login):
    owner.goto("/invitations")
    owner.locator("#target-login").fill(login)
    owner.locator('form[action="/invitations"] button').click()
    member.goto("/invitations/accept")
    member.locator("#join-token").fill(owner.locator("#invite-token").input_value())
    member.locator('form[action="/invitations/accept"] button').click()
    member.wait_for_url("**/inbox")
    return member.locator("body").get_attribute("data-actor-id")


def submit_and_return(page, button):
    # A POST that redirects back to the same URL can still be showing the old
    # form. Observe the new document before reading controls or reloading.
    original_url = page.url
    with page.expect_event("framenavigated", predicate=lambda frame: frame == page.main_frame):
        button.click()
    page.wait_for_load_state("load")
    expect(page).to_have_url(original_url)


def change_member(owner, login, label):
    owner.goto("/org/members")
    row = owner.locator(f'article[data-login="{login}"]')
    row.locator("summary", has_text=label).click()
    submit_and_return(owner, row.get_by_role("button", name=f"确认{label}", exact=True))


def assign(owner, project, actor, role):
    owner.goto(project + "/members")
    form = owner.locator(f'form:has(input[name="target_id"][value="{actor}"])')
    form.locator(f'input[name="roles"][value="{role}"]').check()
    submit_and_return(owner, form.locator('button[type="submit"]'))
    expect(form.locator(f'input[name="roles"][value="{role}"]')).to_be_checked()


def configure_executor(owner, project):
    owner.goto(project + "/agents")
    expect(owner.locator("main")).to_contain_text("待配置")
    owner.locator('.wl-sidebar a[href="/org/agents"]').click()
    creation = owner.locator('form[action="/org/agents"]')
    creation.locator('input[name="display_name"]').fill("迭代助手")
    creation.locator('[name="model_alias"]').select_option("fast")
    creation.locator('[name="capabilities"][value="engineering"]').check()
    for tool in ("project_read", "propose_change"):
        creation.locator(f'[name="tools"][value="{tool}"]').check()
    submit_and_return(owner, creation.locator('button[type="submit"]'))
    expect(owner.locator("[data-agent-id]", has_text="迭代助手")).to_be_visible()
    owner.goto(project + "/agents")
    row = owner.locator("[data-agent-id]", has_text="迭代助手")
    grant = row.locator('[name="capabilities"][value="engineering"]')
    expect(grant).not_to_be_checked()
    grant.check()
    submit_and_return(owner, row.get_by_role("button", name="保存分配"))
    owner.reload()
    expect(grant).to_be_checked()


def test_team_without_seed(team_sessions):
    owner = team_sessions("zhou", "周宁")
    partner = team_sessions("han", "韩青")
    writer = team_sessions("xu", "韩青", width=375)
    product = create_org(owner, "青山工作室")
    expect(owner.locator('.wl-sidebar a[href="/projects/new"]')).to_be_visible()
    partner_actor = invite(owner, partner, "han")
    writer_actor = invite(owner, writer, "xu")
    assert partner_actor != writer_actor

    first = new_project(owner, "筛选体验")
    second = new_project(owner, "内部工具")
    research = create_org(partner, "交互研究室")
    third = new_project(partner, "访谈记录")
    assert research != product
    assert owner.request.get(third).status == partner.request.get(first).status == 404
    assert writer.request.get(first).status == writer.request.get(second).status == 404
    assert "旧项目" not in owner.content() and "历史组织" not in owner.content()
    writer.goto("/private")
    writer.locator("#draft-goal").fill("按负责人筛选任务")
    writer.locator("#draft-note").fill("仅作者可见的草稿备注")
    writer.locator('form[action="/drafts"] button').click()
    expect(writer.locator("#draft-title")).to_be_visible()
    original_draft = writer.url
    assert owner.request.get(original_draft).status == 404
    expect(writer.locator("#share-project")).to_have_count(0)

    assign(owner, first, writer_actor, "collaborator")
    assign(owner, second, partner_actor, "observer")
    configure_executor(owner, first)
    owner.goto(second + "/agents")
    expect(owner.locator('[name="capabilities"][value="engineering"]')).not_to_be_checked()
    writer.reload()
    assert writer.request.get(first).status == 200
    assert writer.request.get(second).status == 404
    writer.locator("#grant-project").select_option(first.split("/")[-1])
    writer.locator('form[action="/grants"] input[value="goal"]').check()
    writer.locator('form[action="/grants"] button').click()
    expect(writer.get_by_role("button", name="撤销委托")).to_be_visible()
    writer.locator("#share-project").select_option(first.split("/")[-1])
    writer.locator('form[action*="share-preview"] input[value="goal"]').check()
    writer.get_by_role("button", name="预览分享").click()
    expect(writer.locator("#share-preview")).to_be_visible()
    expect(writer.locator("#share-preview")).not_to_contain_text("仅作者可见的草稿备注")
    writer.get_by_role("button", name="确认发布").click()
    # Wait for the redirected draft to show the published copy before measuring its layout.
    expect(writer).to_have_url(original_draft)
    expect(writer.locator('section[aria-labelledby="shares-title"]')).to_contain_text("按负责人筛选任务")
    assert writer.evaluate("document.documentElement.scrollWidth <= innerWidth")
    owner.goto("/private")
    expect(owner.locator("main")).to_contain_text("按负责人筛选任务")
    assert "仅作者可见的草稿备注" not in owner.content()

    partner.locator("[data-org-switcher]").click()
    partner.locator(f'.wl-org-option[value="{product}"]').click()
    partner.wait_for_url("**/inbox")
    assert partner.request.get(second).status == 200
    assert partner.request.get(first).status == partner.request.get(third).status == 404
    assert "按负责人筛选任务" not in partner.request.get("/private").text()
    expect(partner.locator('.wl-sidebar a[href="/projects/new"]')).to_have_count(0)

    later = team_sessions("wu", "吴桐")
    invite(owner, later, "wu")
    owner.goto("/org/members")
    member_count = owner.locator("article[data-member-id]").count()
    assert member_count == 4
    assert later.request.get(first).status == 404
    change_member(owner, "xu", "暂停")
    writer.goto("/")
    writer.wait_for_url("**/organizations")
    assert "青山工作室" not in writer.content()
    change_member(owner, "xu", "恢复")
    writer.reload()
    writer.locator(f'main button[value="{product}"]').click()
    writer.wait_for_url("**/inbox")
    writer.goto(original_draft)
    expect(writer.locator("main")).to_contain_text("已撤销")
    change_member(owner, "xu", "移除")
    new_actor = invite(owner, writer, "xu")
    assert new_actor != writer_actor
    assert writer.request.get(original_draft).status == writer.request.get(first).status == 404
    assert "按负责人筛选任务" in owner.request.get("/private").text()
    assert partner.request.get(second).status == 200
