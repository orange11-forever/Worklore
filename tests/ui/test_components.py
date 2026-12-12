import re
import xml.etree.ElementTree as ET

from worklore.db import PACKAGE

from .conftest import INLINE, candidate, person


def test_same_name_is_disambiguated(macro):
    html = macro("identity.html", "nameplate", person("周宁", "zhouning"), disambiguate=True)
    assert "周宁" in html and "@zhouning" in html


def test_nameplate_departed_and_without_disambiguation(macro):
    plain = macro("identity.html", "nameplate", person("周宁", "zhouning"), disambiguate=False)
    departed = macro("identity.html", "nameplate", person("周宁", "zhouning", departed=True))
    assert "周宁" in plain and "@zhouning" not in plain
    assert "已离开" in departed


def test_agent_and_human_avatars_differ(macro):
    assert "wl-avatar--agent" in macro("identity.html", "avatar", person("测试", "tester", kind="org_agent"))
    assert "wl-avatar--human" in macro("identity.html", "avatar", person("周宁", "zhouning"))
    personal = macro("identity.html", "avatar", person("助理", "helper", kind="personal", owner_name="周宁"))
    assert "wl-avatar--agent" in personal and "wl-avatar--personal" in personal


def test_status_chip_has_text(macro):
    html = macro("status.html", "status_chip", "bad", "3/4 退回")
    assert "wl-chip--bad" in html and "3/4 退回" in html


def test_member_picker_submits_ids_and_reasons(macro):
    html = macro(
        "forms.html",
        "member_picker",
        "assignee",
        [
            candidate("m1", "周宁", username="zhouning"),
            candidate("m2", "周宁", disabled_reason="未加入项目", username="zhou-ning"),
        ],
    )
    assert 'value="m1"' in html and "未加入项目" in html and re.search(r'value="m2"[^>]*disabled', html)
    assert "@zhouning" in html and "@zhou-ning" in html


def test_command_fields_hidden_inputs(macro):
    html = macro("forms.html", "command_fields", "csrf-tok", 7, "cmd-uuid")
    assert 'name="csrf_token" value="csrf-tok"' in html
    assert 'name="expected_version" value="7"' in html
    assert 'name="command_id" value="cmd-uuid"' in html


def test_role_chips_editable(macro):
    html = macro("data.html", "role_chips", ("owner",), name="roles", choices=("owner", "reviewer"))
    assert re.search(r'type="checkbox"[^>]*name="roles"[^>]*value="owner"[^>]*checked', html)


def test_field_preview_hides_excluded_values(macro):
    html = macro(
        "evidence.html",
        "field_preview",
        [
            {"label": "目标", "value": "公开目标文本", "shared": True},
            {"label": "私人备注", "value": "绝不外泄的私人草稿", "shared": False},
        ],
    )
    assert "公开目标文本" in html and "将分享" in html
    assert "绝不外泄的私人草稿" not in html and "不分享" in html


def test_checklist_inputs_are_required(macro):
    html = macro("evidence.html", "checklist", "checks", [{"id": "scope", "label": "改动范围", "href": "#diff"}])
    assert 'name="checks"' in html and 'value="scope"' in html and "required" in html


def test_components_have_no_inline_code(all_macro_samples):
    assert not any(INLINE.search(html) for html in all_macro_samples)


def test_icons_sprite_contains_all_required_symbols():
    sprite = PACKAGE / "static" / "ui" / "icons.svg"
    text = sprite.read_text(encoding="utf-8")
    assert not INLINE.search(text)
    root = ET.fromstring(text)
    ns = "{http://www.w3.org/2000/svg}"
    symbols = {el.attrib["id"]: el for el in root.findall(f"{ns}symbol")}
    required = {
        "inbox", "work", "lock", "folder", "chevron-right", "chevron-down",
        "plus", "search", "settings", "users", "bot", "sun", "moon",
        "monitor", "log-out", "x", "check", "alert", "external", "copy",
    }
    assert required <= set(symbols)
    for sym_id in required:
        sym = symbols[sym_id]
        assert sym.attrib.get("viewBox") == "0 0 16 16"
        assert sym.attrib.get("stroke") == "currentColor"
        assert sym.attrib.get("stroke-width") == "1.5"
        assert sym.attrib.get("fill") == "none"
