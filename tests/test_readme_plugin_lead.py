"""BUI-2812: README "Use Lifescape in Claude" leads with the public plugin install, and the
"Deploy your own" table names the optional ``USAGE_TOKEN`` for ``GET /api/usage``."""

from __future__ import annotations

import re
from pathlib import Path

from test_signup_docs import _deploy_table_rows, _env_example_entries

from lifescape.usage import USAGE_PATH, USAGE_TOKEN_ENV

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
MARKETPLACE_ADD = "/plugin marketplace add buildproven/lifescape"
PLUGIN_INSTALL = "/plugin install lifescape@lifescape"


def _first_section() -> str:
    text = README.read_text(encoding="utf-8")
    headings = list(re.finditer(r"^## .+$", text, flags=re.MULTILINE))
    assert len(headings) > 1, "README needs a first ## section followed by another"
    return text[headings[0].end() : headings[1].start()]


def _first_subsection(section: str) -> tuple[str, str]:
    headings = list(re.finditer(r"^### (.+)$", section, flags=re.MULTILINE))
    assert headings, "README first section has no ### subsection"
    end = headings[1].start() if len(headings) > 1 else len(section)
    return headings[0].group(1).strip(), section[headings[0].end() : end]


def test_bui_2812_first_subsection_is_the_public_plugin_install() -> None:
    title, body = _first_subsection(_first_section())

    assert "plugin" in title.lower()
    assert "Claude Code" in title
    assert MARKETPLACE_ADD in body
    assert PLUGIN_INSTALL in body
    assert body.index(MARKETPLACE_ADD) < body.index(PLUGIN_INSTALL)


def test_bui_2812_plugin_install_leads_every_other_install_path() -> None:
    section = _first_section()
    install = section.index(PLUGIN_INSTALL)

    for later in (
        "### Connect from claude.ai",
        "lifescape.mcpb",
        "claude mcp add",
        "lifescape-skill.zip",
    ):
        assert later in section, later
        assert install < section.index(later), f"the plugin install must come before {later}"


def test_bui_2812_stdio_server_stays_a_named_local_alternative() -> None:
    section = " ".join(_first_section().split())
    stdio = section.index("claude mcp add")
    lead_in = section[section.rindex("**Claude Code", 0, stdio) : stdio]

    assert "local" in lead_in.lower()
    assert "~/.claude/skills" in lead_in


def test_bui_2812_deploy_table_names_optional_usage_token_for_api_usage() -> None:
    holds = _deploy_table_rows().get(USAGE_TOKEN_ENV, "")

    assert holds.startswith("optional"), holds
    assert f"`GET {USAGE_PATH}`" in holds


def test_bui_2812_deploy_section_says_how_to_read_the_counts() -> None:
    text = README.read_text(encoding="utf-8")
    match = re.search(r"^### Deploy your own$(.*?)(?=^##)", text, flags=re.MULTILINE | re.DOTALL)
    assert match, "README has no 'Deploy your own' section"
    body = " ".join(match.group(1).split())

    assert f"`Authorization: Bearer <{USAGE_TOKEN_ENV}>`" in body
    assert "401" in body[body.index(f"`GET {USAGE_PATH}`") :]


def test_bui_2812_env_example_keeps_usage_token_empty() -> None:
    assert _env_example_entries().get(USAGE_TOKEN_ENV) == ""
