import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parents[2] / "src" / "worklore" / "static" / "ui" / "worklore.css"

THEMES = ("light", "dark", "system")
REQUIRED = {
    "--bg", "--bg-subtle", "--bg-raised", "--bg-selected",
    "--fg", "--fg-muted", "--fg-subtle",
    "--line", "--line-strong",
    "--accent", "--accent-fg",
    "--agent", "--agent-bg", "--human", "--human-bg",
    "--ok", "--ok-bg", "--bad", "--bad-bg", "--warn", "--warn-bg",
    "--focus",
}
TEXT_PAIRS = [
    ("--fg", "--bg"), ("--fg", "--bg-subtle"), ("--fg-muted", "--bg"), ("--fg-muted", "--bg-subtle"),
    ("--accent-fg", "--accent"), ("--accent", "--bg"),
    ("--ok", "--ok-bg"), ("--bad", "--bad-bg"), ("--warn", "--warn-bg"),
    ("--human", "--human-bg"), ("--agent", "--agent-bg"),
]

_SELECTORS = {
    "light": r':root,\s*\[data-theme="light"\]\s*\{',
    "dark": r'(?<![\w-])\[data-theme="dark"\]\s*\{',
    "system": r'@media\s*\(prefers-color-scheme:\s*dark\)\s*\{\s*\[data-theme="system"\]\s*\{',
}
_TOKEN = re.compile(r"(--[a-z][a-z0-9-]*)\s*:\s*(#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?)\s*;")


def _strip_comments(text):
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def tokens(theme):
    css = _strip_comments(CSS.read_text(encoding="utf-8"))
    matches = list(re.finditer(_SELECTORS[theme], css))
    assert len(matches) == 1, f"expected exactly one {theme} theme block"
    start = matches[0].end()
    body = css[start:css.index("}", start)]
    found = {}
    for name, value in _TOKEN.findall(body):
        assert name not in found, f"{name} defined twice in {theme}"
        found[name] = value.lower()
    return found


def _rgba(hex_value):
    h = hex_value.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return r, g, b, a


def composite(fg_hex, bg_hex):
    """Blend a (possibly translucent) colour over an opaque background."""
    r, g, b, a = _rgba(fg_hex)
    br, bgc, bb, _ = _rgba(bg_hex)
    mixed = (round(c * a + d * (1 - a)) for c, d in ((r, br), (g, bgc), (b, bb)))
    return "#" + "".join(f"{c:02x}" for c in mixed)


def _luminance(hex_value):
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b, _ = _rgba(hex_value)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_contrast_helpers():
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#777777", "#777777") == pytest.approx(1.0)
    assert composite("#ff000080", "#ffffff") == "#ff7f7f"


def test_every_theme_defines_same_tokens():
    sets = {name: set(tokens(name)) for name in THEMES}
    assert sets["light"] == sets["dark"] == sets["system"]
    assert REQUIRED <= sets["light"]


def test_system_theme_mirrors_dark():
    assert tokens("system") == tokens("dark")


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("fg,bg", TEXT_PAIRS)
def test_text_contrast_meets_aa(theme, fg, bg):
    t = tokens(theme)
    base = composite(t[bg], t["--bg"])
    assert contrast(composite(t[fg], base), base) >= 4.5


def test_light_badge_text_on_human_fill_is_white():
    t = tokens("light")
    assert t["--human-fg"] == "#ffffff"
    assert contrast("#ffffff", composite(t["--human"], t["--bg"])) >= 4.5


# In dark, no single --human can reach 4.5:1 both on --human-bg (near-black) and
# under white text, so the solid-fill badge text is its own token, --human-fg.
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_badge_text_on_human_fill(theme):
    t = tokens(theme)
    assert contrast(t["--human-fg"], composite(t["--human"], t["--bg"])) >= 4.5


def test_brand_gradient_only_in_brand_rules():
    css = CSS.read_text(encoding="utf-8")
    hits = [m.start() for m in re.finditer(r"#3b5bfd", css, re.IGNORECASE)]
    assert hits and all(".wl-brand" in css[css.rfind("}", 0, i):i] for i in hits)
