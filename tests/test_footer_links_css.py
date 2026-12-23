"""BUI-2776: the footer link rules live in the stylesheets, not in the page templates."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_demo_layout import declarations_for

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "lifescape"
SHARED_LINK = {"font-size": "11px", "font-weight": "700", "text-decoration": "none"}


@pytest.mark.parametrize("page", ["landing", "demo"])
def test_bui_2776_the_template_has_no_inline_footer_rules(page: str) -> None:
    template = (PACKAGE / "templates" / f"{page}.html").read_text(encoding="utf-8")

    assert "<style>" not in template
    assert 'class="footer-links"' in template
    assert f'href="/static/{page}.css"' in template


@pytest.mark.parametrize(
    ("page", "link"),
    [
        ("landing", SHARED_LINK),
        (
            "demo",
            {**SHARED_LINK, "padding-bottom": "4px", "border-bottom": "1px solid currentColor"},
        ),
    ],
)
def test_bui_2776_the_stylesheet_keeps_the_same_rules(page: str, link: dict[str, str]) -> None:
    css = (PACKAGE / "static" / f"{page}.css").read_text(encoding="utf-8")

    assert declarations_for(css, ".footer-links") == {
        "justify-self": "end",
        "display": "flex",
        "gap": "24px",
    }
    assert declarations_for(css, ".footer-links a") == link
