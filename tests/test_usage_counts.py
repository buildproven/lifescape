"""BUI-2376: the hosted MCP server counts tool calls per UTC day, with no user data.

- REQ-USAGE-1: each finished hosted tool call adds 1 to a counter keyed by UTC day, tool name and
  outcome (``ok`` or ``error``) in the hosted store; no user ID, arguments or results are stored.
- REQ-USAGE-2: ``GET /api/usage`` with the owner's ``USAGE_TOKEN`` returns the last 30 days of
  counts as JSON; without it, 401.
- REQ-USAGE-3: when counting fails, the tool call still succeeds, and the failure is logged once
  per process.

The database runs on a SQLite stand-in; no test reaches a network.
"""

from __future__ import annotations

import functools
import logging
import sqlite3
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken
from mcp_types import CallToolResult
from starlette.applications import Starlette
from starlette.testclient import TestClient

from lifescape import mcp_server, usage
from lifescape.discovery import load_catalog
from lifescape.mcp_http import (
    HOSTED_ORIGIN,
    OWNER_PATHS,
    create_http_app,
    create_owner_http_app,
)
from lifescape.mcp_server import CallLimit, create_server
from lifescape.oauth import (
    GITHUB_CLIENT_ID_ENV,
    GITHUB_CLIENT_SECRET_ENV,
    OWNER_ENV,
    SIGNING_KEY_ENV,
)
from lifescape.store import DATABASE_URL_ENV, STORE_ENV, StoreError
from lifescape.store_db import DatabaseStore
from lifescape.usage import USAGE_DAYS, USAGE_PATH, USAGE_TOKEN_ENV

TODAY = date(2026, 12, 12)
DAY = TODAY.isoformat()
SUBJECT = "usage-subject-4711"
BEARER = "usage-bearer-signed-in"
# The owner's admin credential for /api/usage, built from parts (a secret scan reads commits).
ADMIN_CREDENTIAL = "-".join(("usage", "admin", "x" * 32))
QUERY = "Asheville"
CALL_LIMIT = CallLimit(today=lambda: TODAY)
# Not a budget test: the first catalog load must not hit the hosted request budget.
REQUEST_BUDGET = 120.0
_SHARED_CATALOG = functools.cache(load_catalog)


@pytest.fixture(autouse=True)
def shared_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Load the packaged catalog once for this module, not once per server."""
    monkeypatch.setattr(mcp_server, "load_place_catalog", _SHARED_CATALOG)


class _Verifier:
    """One signed-in user for the hosted origin."""

    async def verify_token(self, token: str) -> AccessToken | None:
        if token != BEARER:
            return None
        return AccessToken(
            token=token, client_id="claude", scopes=[], resource=HOSTED_ORIGIN, subject=SUBJECT
        )


def _database(tmp_path: Path) -> DatabaseStore:
    return DatabaseStore.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}")


def _hosted_app(tmp_path: Path, store: DatabaseStore, **kwargs: Any) -> Starlette:
    return create_http_app(
        output_dir=tmp_path / "output",
        base_url=HOSTED_ORIGIN,
        issuer_url=HOSTED_ORIGIN,
        token_verifier=_Verifier(),
        store=store,
        call_limit=CALL_LIMIT,
        request_budget_seconds=REQUEST_BUDGET,
        **kwargs,
    )


@asynccontextmanager
async def _client(app: Starlette) -> AsyncIterator[Client]:
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=HOSTED_ORIGIN,
            headers={"Authorization": f"Bearer {BEARER}"},
        ) as http_client,
    ):
        transport = streamable_http_client(f"{HOSTED_ORIGIN}/api/mcp", http_client=http_client)
        async with Client(transport) as client:
            yield client


def _calls(app: Starlette, *calls: tuple[str, dict[str, Any]]) -> list[CallToolResult]:
    async def main() -> list[CallToolResult]:
        async with _client(app) as client:
            return [await client.call_tool(name, arguments) for name, arguments in calls]

    return anyio.run(main)


def _owner_env(tmp_path: Path, admin: str | None = ADMIN_CREDENTIAL) -> dict[str, str]:
    env = {
        OWNER_ENV: "lifescape-owner",
        GITHUB_CLIENT_ID_ENV: "gh-client-id",
        GITHUB_CLIENT_SECRET_ENV: "gh-client-value-never-shown",
        SIGNING_KEY_ENV: "s" * 48,
        STORE_ENV: "database",
        DATABASE_URL_ENV: f"sqlite:///{tmp_path / 'store.sqlite'}",
    }
    if admin is not None:
        env[USAGE_TOKEN_ENV] = admin
    return env


def _owner_client(tmp_path: Path, store: DatabaseStore, admin: str | None) -> TestClient:
    app = create_owner_http_app(
        output_dir=tmp_path / "output",
        base_url=HOSTED_ORIGIN,
        env=_owner_env(tmp_path, admin),
        store=store,
        call_limit=CALL_LIMIT,
    )
    return TestClient(app, base_url=HOSTED_ORIGIN)


FIND = ("find_place", {"query": QUERY})
# The query is empty, so the tool's input schema refuses it: a failing call.
FIND_FAILS = ("find_place", {"query": ""})


# REQ-USAGE-1 --------------------------------------------------------------------------------


def test_req_usage_1_two_calls_and_one_failing_call_count_ok_2_error_1(tmp_path: Path) -> None:
    store = _database(tmp_path)

    results = _calls(_hosted_app(tmp_path, store), FIND, FIND, FIND_FAILS)

    assert [result.is_error for result in results] == [False, False, True]
    assert usage.usage_counts(store.tool_usage(DAY, DAY)) == {
        DAY: {"find_place": {"ok": 2, "error": 1}}
    }


def test_req_usage_1_the_counter_row_holds_no_user_id_or_arguments(tmp_path: Path) -> None:
    store = _database(tmp_path)

    _calls(_hosted_app(tmp_path, store), FIND, FIND_FAILS)

    with sqlite3.connect(tmp_path / "store.sqlite") as connection:
        cursor = connection.execute(f"SELECT * FROM {usage.USAGE_TABLE}")
        columns = {description[0] for description in cursor.description}
        rows = cursor.fetchall()
    assert columns == {"day", "tool", "outcome", "calls"}
    assert sorted(rows) == [(DAY, "find_place", "error", 1), (DAY, "find_place", "ok", 1)]
    stored = repr(rows)
    for private in (SUBJECT, BEARER, QUERY):
        assert private not in stored


def test_req_usage_1_run_tool_counts_under_the_tool_it_runs(tmp_path: Path) -> None:
    store = _database(tmp_path)

    _calls(
        _hosted_app(tmp_path, store),
        ("run_tool", {}),
        ("run_tool", {"tool": "find_place", "arguments": {"query": QUERY}}),
        ("run_tool", {"tool": "find_place", "arguments": {"query": ""}}),
        # A tool name the server does not have is client text: it is never stored as a key.
        ("run_tool", {"tool": "not-a-tool-name"}),
    )

    assert usage.usage_counts(store.tool_usage(DAY, DAY)) == {
        DAY: {
            "find_place": {"ok": 1, "error": 1},
            "run_tool": {"ok": 1, "error": 1},
        }
    }


def test_req_usage_1_an_unknown_tool_name_is_not_stored(tmp_path: Path) -> None:
    store = _database(tmp_path)

    results = _calls(_hosted_app(tmp_path, store), ("no_such_tool", {}))

    assert results[0].is_error
    assert store.tool_usage(DAY, DAY) == []


def test_req_usage_1_the_stdio_server_counts_nothing(tmp_path: Path) -> None:
    store = _database(tmp_path)
    server = create_server(output_dir=tmp_path / "output", store=store, call_limit=CALL_LIMIT)

    async def main() -> None:
        async with Client(server) as client:
            await client.call_tool(*FIND)

    anyio.run(main)

    assert store.tool_usage(DAY, DAY) == []


def test_req_usage_1_two_stores_on_one_database_add_to_one_count(tmp_path: Path) -> None:
    first, second = _database(tmp_path), _database(tmp_path)

    first.count_tool_call(DAY, "find_place", usage.OK)
    second.count_tool_call(DAY, "find_place", usage.OK)
    second.count_tool_call(DAY, "find_place", usage.ERROR)

    assert first.tool_usage(DAY, DAY) == [
        (DAY, "find_place", "error", 1),
        (DAY, "find_place", "ok", 2),
    ]


def test_req_usage_1_an_outcome_other_than_ok_or_error_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="outcome"):
        usage.record_tool_call(_database(tmp_path), DAY, "find_place", "maybe")


# REQ-USAGE-2 --------------------------------------------------------------------------------


def test_req_usage_2_the_usage_route_is_an_owner_path() -> None:
    assert USAGE_PATH == "/api/usage"
    assert USAGE_PATH in OWNER_PATHS


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-value"},
        {"Authorization": f"Basic {ADMIN_CREDENTIAL}"},
        {"Authorization": f"Bearer {ADMIN_CREDENTIAL}x"},
    ],
    ids=["none", "wrong", "not-bearer", "longer"],
)
def test_req_usage_2_without_the_token_the_route_answers_401(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    store = _database(tmp_path)
    store.count_tool_call(DAY, "find_place", usage.OK)

    with _owner_client(tmp_path, store, ADMIN_CREDENTIAL) as client:
        response = client.get(USAGE_PATH, headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "find_place" not in response.text


def test_req_usage_2_an_unreadable_store_answers_503_without_its_address(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Unreadable(DatabaseStore):
        def tool_usage(self, since: str, until: str) -> list[tuple[str, str, str, int]]:
            raise StoreError(f"{self.label} is unreachable: OperationalError: timeout")

    store = Unreadable.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}")

    with (
        caplog.at_level(logging.ERROR, logger=usage.LOGGER.name),
        _owner_client(tmp_path, store, ADMIN_CREDENTIAL) as client,
    ):
        response = client.get(USAGE_PATH, headers={"Authorization": f"Bearer {ADMIN_CREDENTIAL}"})

    assert response.status_code == 503
    assert response.json()["error"] == "store_unavailable"
    assert str(tmp_path) not in response.text
    assert "is unreachable" in caplog.text


@pytest.mark.parametrize("admin", [None, "", "   "], ids=["unset", "empty", "blank"])
def test_req_usage_2_with_no_token_set_every_request_answers_401(
    tmp_path: Path, admin: str | None
) -> None:
    store = _database(tmp_path)

    with _owner_client(tmp_path, store, admin) as client:
        for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer    "}):
            assert client.get(USAGE_PATH, headers=headers).status_code == 401


def test_req_usage_2_with_the_token_the_route_returns_the_last_30_days(tmp_path: Path) -> None:
    store = _database(tmp_path)
    oldest = (TODAY - timedelta(days=USAGE_DAYS - 1)).isoformat()
    too_old = (TODAY - timedelta(days=USAGE_DAYS)).isoformat()
    for day, tool, outcome in (
        (DAY, "find_place", usage.OK),
        (DAY, "find_place", usage.OK),
        (DAY, "find_place", usage.ERROR),
        (oldest, "discover_towns", usage.OK),
        (too_old, "explain_town", usage.OK),
    ):
        store.count_tool_call(day, tool, outcome)

    with _owner_client(tmp_path, store, ADMIN_CREDENTIAL) as client:
        response = client.get(USAGE_PATH, headers={"Authorization": f"Bearer {ADMIN_CREDENTIAL}"})

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "from": oldest,
        "to": DAY,
        "days": {
            DAY: {"find_place": {"ok": 2, "error": 1}},
            oldest: {"discover_towns": {"ok": 1, "error": 0}},
        },
    }


def test_req_usage_2_hosted_calls_show_in_the_usage_route(tmp_path: Path) -> None:
    store = _database(tmp_path)
    _calls(_hosted_app(tmp_path, store), FIND, FIND, FIND_FAILS)

    with _owner_client(tmp_path, store, ADMIN_CREDENTIAL) as client:
        response = client.get(USAGE_PATH, headers={"Authorization": f"Bearer {ADMIN_CREDENTIAL}"})

    assert response.status_code == 200, response.text
    assert response.json()["days"] == {DAY: {"find_place": {"ok": 2, "error": 1}}}


# REQ-USAGE-3 --------------------------------------------------------------------------------


class _BrokenUsageStore(DatabaseStore):
    """A database store whose usage counter cannot be written."""

    def count_tool_call(self, day: str, tool: str, outcome: str) -> None:
        raise StoreError(f"{self.label} refused the request: OperationalError: disk full")


@pytest.fixture
def fresh_failure_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process that has not logged a counting failure yet."""
    monkeypatch.setattr(usage, "FAILURE_LOG", usage.FailureLog())


@pytest.mark.usefixtures("fresh_failure_log")
def test_req_usage_3_a_store_error_does_not_fail_the_tool_call(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _BrokenUsageStore.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}")

    with caplog.at_level(logging.ERROR, logger=usage.LOGGER.name):
        results = _calls(_hosted_app(tmp_path, store), FIND, FIND)

    assert [result.is_error for result in results] == [False, False]
    failures = [record for record in caplog.records if record.name == usage.LOGGER.name]
    assert len(failures) == 1
    assert "disk full" in failures[0].getMessage()
    assert SUBJECT not in caplog.text
    assert QUERY not in caplog.text


@pytest.mark.usefixtures("fresh_failure_log")
def test_req_usage_3_a_failing_call_keeps_its_own_error_when_counting_fails(
    tmp_path: Path,
) -> None:
    store = _BrokenUsageStore.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}")

    (result,) = _calls(_hosted_app(tmp_path, store), FIND_FAILS)

    assert result.is_error
    assert "disk full" not in str(result.content)


@pytest.mark.usefixtures("fresh_failure_log")
def test_req_usage_3_the_failure_is_logged_once_per_process(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken:
        def count_tool_call(self, day: str, tool: str, outcome: str) -> None:
            raise StoreError("database store is unreachable")

        def tool_usage(self, since: str, until: str) -> list[tuple[str, str, str, int]]:
            return []

    with caplog.at_level(logging.ERROR, logger=usage.LOGGER.name):
        for outcome in (usage.OK, usage.ERROR, usage.OK):
            usage.record_tool_call(Broken(), DAY, "find_place", outcome)

    failures = [record for record in caplog.records if record.name == usage.LOGGER.name]
    assert len(failures) == 1
    assert "database store is unreachable" in failures[0].getMessage()


class _StalledUsageStore(DatabaseStore):
    """A database store whose usage counter write hangs (a lock or pool checkout that stalls)
    until the test releases it. A tool result that waits for the write comes back only after
    ``finished`` is set, whatever the speed of the machine."""

    def count_tool_call(self, day: str, tool: str, outcome: str) -> None:
        self.release.wait(timeout=10)
        self.finished.set()

    release = threading.Event()
    finished = threading.Event()


@pytest.mark.usefixtures("fresh_failure_log")
def test_req_usage_3_a_stalled_count_does_not_hold_the_tool_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(usage, "COUNT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(_StalledUsageStore, "release", threading.Event())
    monkeypatch.setattr(_StalledUsageStore, "finished", threading.Event())
    store = _StalledUsageStore.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}")

    with caplog.at_level(logging.ERROR, logger=usage.LOGGER.name):
        (result,) = _calls(_hosted_app(tmp_path, store), FIND)
    held = store.finished.is_set()
    store.release.set()

    assert not result.is_error
    assert not held, "the tool result waited for the stalled count"
    failures = [record for record in caplog.records if record.name == usage.LOGGER.name]
    assert len(failures) == 1
    assert "timed out" in failures[0].getMessage()
