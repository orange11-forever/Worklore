from playwright.sync_api import expect

from tests.source_case import SourceCase
from tests.ui.test_briefs import login


def test_sources_browser(case, tmp_path, monkeypatch, workspace_server, page):
    s = SourceCase(case, tmp_path, monkeypatch)
    s.register()
    login(page, workspace_server, case, "lin")
    page.goto(workspace_server + "/org/sources")
    page.get_by_role("button", name="批准来源").click()
    expect(page.get_by_text("待项目启用")).to_be_visible()
    page.goto(workspace_server + s.path + "/sources")
    for name in ("林悦", "项目协调智能体"):
        page.get_by_role("checkbox", name=name, exact=False).check()
    page.get_by_role("button", name="启用所选读者").click()
    expect(page.get_by_text("待同步")).to_be_visible()
    s.refresh()
    page.reload()
    expect(page.get_by_text("部分收录")).to_be_visible()
    assert str(tmp_path) not in page.content()
    assert s.get("/org/sources", "chen").status_code == 403
    # Send the forbidden path directly because the scenario helper itself uses "path".
    client = case.clients["lin"]
    home = case.home("lin")
    response = client.post(s.path + "/sources", data={
        "binding_id": str(s.binding), "action": "enable", "path": "C:/", "readers": [str(s.owner.id)],
        "expected_version": 3, "command_id": str(s.binding), "csrf_token": case.csrf(home),
        "context_version": home.text.split('data-context-version="', 1)[1].split('"', 1)[0],
    }, follow_redirects=False)
    assert response.status_code == 422
