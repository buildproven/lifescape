"""BUI-2527: README describes what the public site runs, not a static site with no app code.

``api/index.py`` serves the public site from ``lifescape.web.create_hosted_site``: the tour and
demo pages, the hosted MCP server at ``/api/mcp``, and its GitHub OAuth routes.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
VERCEL_ENTRY = ROOT / "api" / "index.py"


def _what_lifescape_does() -> str:
    text = README.read_text(encoding="utf-8")
    pattern = r"^## What Lifescape does$(.*?)(?=^## )"
    match = re.search(pattern, text, flags=re.MULTILINE | re.DOTALL)
    assert match, "README has no 'What Lifescape does' section"
    return " ".join(match.group(1).split())


def test_bui_2527_vercel_entry_serves_the_hosted_site_with_mcp() -> None:
    entry = VERCEL_ENTRY.read_text(encoding="utf-8")
    assert "create_hosted_site" in entry
    assert "/api/mcp" in entry


def test_bui_2527_readme_does_not_call_the_public_site_static() -> None:
    section = _what_lifescape_does().lower()
    assert "site is static" not in section
    assert "runs no app code" not in section


def test_bui_2527_readme_says_the_public_site_serves_the_hosted_mcp_server() -> None:
    section = _what_lifescape_does()
    assert "/api/mcp" in section
    assert "GitHub sign-in" in section
    assert "the web app itself runs only on your computer" in section
