"""BUI-2607: `.env.example` and the README deploy table name ``LIFESCAPE_DAILY_CALLS``."""

from __future__ import annotations

from test_signup_docs import _deploy_table_rows, _env_example_entries

from lifescape.mcp_server import DAILY_CALLS_ENV, daily_calls_from_env


def test_env_example_names_lifescape_daily_calls_empty() -> None:
    entries = _env_example_entries()

    assert entries.get(DAILY_CALLS_ENV) == ""
    assert daily_calls_from_env({DAILY_CALLS_ENV: ""}) == daily_calls_from_env({})


def test_readme_deploy_table_names_lifescape_daily_calls_with_its_default() -> None:
    holds = _deploy_table_rows().get(DAILY_CALLS_ENV, "")

    assert holds.startswith("optional")
    assert str(daily_calls_from_env({})) in holds
