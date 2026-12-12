import pytest

from worklore.ui.security import SECURITY_HEADERS

from .conftest import INLINE

COMPONENTS = [
    "buttons",
    "status",
    "avatar",
    "nameplate",
    "member-picker",
    "role-chips",
    "mono-id",
    "table",
    "kv",
    "timeline",
    "diff",
    "field-preview",
    "checklist",
    "dialog",
    "banner",
    "empty",
]


def test_gallery_lists_every_component(dev_client):
    html = dev_client.get("/dev/ui").text
    assert all(f'id="c-{name}"' in html for name in COMPONENTS)
    assert "组件样板 · 虚构数据" in html
    assert not INLINE.search(html)


def test_gallery_theme_override(dev_client):
    assert 'data-theme="dark"' in dev_client.get("/dev/ui?theme=dark").text
    assert 'data-theme="light"' in dev_client.get("/dev/ui?theme=light").text


@pytest.mark.parametrize("variant", ["zero", "single-member", "multi-owner", "long-names", "demo"])
def test_shell_variants_render(dev_client, variant):
    response = dev_client.get(f"/dev/ui/shell/{variant}")
    assert response.status_code == 200 and not INLINE.search(response.text)


def test_shell_unknown_variant_returns_404(dev_client):
    assert dev_client.get("/dev/ui/shell/does-not-exist").status_code == 404


def test_member_samples_cover_review_sizes(dev_client):
    html = dev_client.get("/dev/ui").text
    for size in (0, 1, 3, 30):
        assert f'data-candidates="{size}"' in html
    assert "@zhouning" in html and "@zhou-ning" in html


def test_zero_org_variant_has_no_fiction(dev_client):
    html = dev_client.get("/dev/ui/shell/zero").text
    assert "助理" not in html and "/projects/" not in html


def test_long_names_sample_is_60_unbroken_chars():
    from worklore.ui.samples import SHELL_VARIANTS

    shell = SHELL_VARIANTS["long-names"]
    assert shell.org is not None
    assert len(shell.org.name) == 60 and " " not in shell.org.name
    assert shell.projects and len(shell.projects[0].name) == 60 and " " not in shell.projects[0].name


def test_fragment_and_partial_swap_route(dev_client):
    full = dev_client.get("/dev/ui/fragment/1")
    assert full.status_code == 200 and 'id="fragment"' in full.text and not INLINE.search(full.text)
    part = dev_client.get("/dev/ui/fragment/2", headers={"X-Worklore-Partial": "1"})
    assert part.status_code == 200 and "<html" not in part.text and "片段 2" in part.text
    assert part.headers["vary"] == "X-Worklore-Partial"
    assert dev_client.get("/dev/ui/fragment/9").status_code == 404


def test_form_submit_counter_and_switch_route(dev_client):
    page = dev_client.get("/dev/ui/form")
    assert page.status_code == 200 and 'data-submit-count' in page.text and not INLINE.search(page.text)
    token = page.text.split('name="token" value="', 1)[1].split('"', 1)[0]
    res = dev_client.post("/dev/ui/form", data={"token": token}, follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == f"/dev/ui/form?token={token}"
    after = dev_client.get(res.headers["location"])
    assert 'data-submit-count>1<' in after.text
    sw = dev_client.post("/dev/ui/switch", data={"org_id": "org-2"}, follow_redirects=False)
    assert sw.status_code == 303


def test_security_headers_match_app(dev_client):
    assert dev_client.get("/dev/ui").headers["content-security-policy"] == SECURITY_HEADERS["Content-Security-Policy"]
