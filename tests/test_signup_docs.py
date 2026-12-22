"""BUI-2710: README "Deploy your own" and `.env.example` name ``LIFESCAPE_SIGNUP``.

``src/lifescape/oauth.py::OAuthSettings`` reads the optional variable (BUI-2212): ``open`` lets
any GitHub login sign in; unset or ``owner`` keeps sign-in to ``OWNER_GITHUB_LOGIN``.
"""

from __future__ import annotations

import re
from pathlib import Path

from lifescape.oauth import (
    GITHUB_CLIENT_ID_ENV,
    GITHUB_CLIENT_SECRET_ENV,
    MIN_SIGNING_KEY_LENGTH,
    OWNER_ENV,
    SIGNING_KEY_ENV,
    SIGNUP_ENV,
    SIGNUP_OPEN,
    SIGNUP_OWNER,
    OAuthSettings,
)

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
ENV_EXAMPLE = ROOT / ".env.example"


def _deploy_table_rows() -> dict[str, str]:
    text = README.read_text(encoding="utf-8")
    match = re.search(r"^### Deploy your own$(.*?)(?=^##)", text, flags=re.MULTILINE | re.DOTALL)
    assert match, "README has no 'Deploy your own' section"
    rows: dict[str, str] = {}
    for line in match.group(1).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 2 and cells[0].startswith("`") and cells[0].endswith("`"):
            rows[cells[0].strip("`")] = cells[1]
    return rows


def _env_example_entries() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            name, _, value = stripped.partition("=")
            entries[name] = value
    return entries


def _required_env() -> dict[str, str]:
    return {
        OWNER_ENV: "Lifescape-Owner",
        GITHUB_CLIENT_ID_ENV: "gh-client-id",
        GITHUB_CLIENT_SECRET_ENV: "-".join(("gh", "client", "value")),
        SIGNING_KEY_ENV: "k" * MIN_SIGNING_KEY_LENGTH,
    }


def test_bui_2710_readme_deploy_table_names_signup() -> None:
    rows = _deploy_table_rows()
    assert SIGNUP_ENV in rows, "README 'Deploy your own' table has no LIFESCAPE_SIGNUP row"
    holds = rows[SIGNUP_ENV]
    assert holds.startswith("optional")
    assert f"`{SIGNUP_OPEN}`" in holds
    assert f"`{SIGNUP_OWNER}`" in holds
    assert "unset" in holds


def test_bui_2710_env_example_names_signup_with_owner_only_default() -> None:
    entries = _env_example_entries()
    assert SIGNUP_ENV in entries, ".env.example does not name LIFESCAPE_SIGNUP"
    settings = OAuthSettings.from_env({**_required_env(), SIGNUP_ENV: entries[SIGNUP_ENV]})
    assert settings.open_signup is False


def test_bui_2710_env_example_comment_explains_signup_values() -> None:
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith(f"{SIGNUP_ENV}="))
    comment = lines[index - 1]
    assert comment.startswith("#")
    assert SIGNUP_OPEN in comment
    assert SIGNUP_OWNER in comment
    assert OWNER_ENV in comment
