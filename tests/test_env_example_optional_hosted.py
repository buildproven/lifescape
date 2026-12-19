"""`.env.example` names the optional hosted settings and keeps their defaults (BUI-2607)."""

from __future__ import annotations

from pathlib import Path

from lifescape.mcp_server import DAILY_CALLS_ENV, DEFAULT_DAILY_CALLS, daily_calls_from_env
from lifescape.oauth import (
    GITHUB_CLIENT_ID_ENV,
    GITHUB_CLIENT_SECRET_ENV,
    OWNER_ENV,
    SIGNING_KEY_ENV,
    SIGNUP_ENV,
    OAuthSettings,
)

ENV_EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"


def _entries() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, _, value = stripped.partition("=")
        entries[name] = value
    return entries


def test_env_example_names_the_optional_hosted_settings() -> None:
    entries = _entries()
    assert SIGNUP_ENV in entries
    assert DAILY_CALLS_ENV in entries


def test_env_example_daily_calls_value_keeps_the_default() -> None:
    value = _entries()[DAILY_CALLS_ENV]
    assert daily_calls_from_env({DAILY_CALLS_ENV: value}) == DEFAULT_DAILY_CALLS


def test_env_example_signup_value_keeps_owner_only_sign_in() -> None:
    env = {
        OWNER_ENV: "octocat",
        GITHUB_CLIENT_ID_ENV: "client-id",
        GITHUB_CLIENT_SECRET_ENV: "-".join(("client", "value")),
        SIGNING_KEY_ENV: "k" * 48,
        SIGNUP_ENV: _entries()[SIGNUP_ENV],
    }
    assert OAuthSettings.from_env(env).open_signup is False
