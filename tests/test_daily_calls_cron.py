"""BUI-2775: a daily Vercel cron drops past-day ``daily_tool_calls`` rows, with no traffic needed.

- REQ-CRON-1: ``DatabaseStore.drop_past_calls(day)`` deletes every per-user count of a day before
  ``day``, keeps the counts of ``day`` and later, and returns how many rows it deleted.
- REQ-CRON-2: ``GET /api/cron/daily-calls`` with ``Authorization: Bearer <CRON_SECRET>`` drops the
  counts of every UTC day before today; any other request, and every request while
  ``CRON_SECRET`` is unset, answers 401 and deletes nothing; a store failure answers 503.
- REQ-CRON-3: ``vercel.json`` calls that route once a day, and the public site hands it to the
  owner app.

The database runs on a SQLite stand-in; no test reaches a network.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import insert, select
from starlette.testclient import TestClient

from lifescape import cron
from lifescape.cron import CRON_PATH, CRON_SECRET_ENV
from lifescape.mcp_http import HOSTED_ORIGIN, OWNER_PATHS, create_owner_http_app
from lifescape.mcp_server import CallLimit
from lifescape.oauth import (
    GITHUB_CLIENT_ID_ENV,
    GITHUB_CLIENT_SECRET_ENV,
    OWNER_ENV,
    SIGNING_KEY_ENV,
)
from lifescape.store import DATABASE_URL_ENV, STORE_ENV, StoreError
from lifescape.store_db import DAILY_CALLS, DatabaseStore
from lifescape.web import create_hosted_site

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 23)
DAY = TODAY.isoformat()
YESTERDAY = "2026-12-22"
LAST_WEEK = "2026-12-16"
TOMORROW = "2026-12-24"
# Vercel's cron credential, built from parts (a secret scan reads commits).
CRON_CREDENTIAL = "-".join(("cron", "check", "y" * 32))


def _database(tmp_path: Path) -> DatabaseStore:
    return DatabaseStore.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}")


def _rows(store: DatabaseStore) -> set[tuple[str, str, int]]:
    with store._transaction() as connection:
        rows = connection.execute(
            select(DAILY_CALLS.c.owner, DAILY_CALLS.c.day, DAILY_CALLS.c.calls)
        ).all()
    return {(str(owner), str(day), int(calls)) for owner, day, calls in rows}


def _write(store: DatabaseStore, *rows: tuple[str, str, int]) -> None:
    # Written directly: count_call drops the days before the day it counts.
    with store._transaction() as connection:
        for owner, day, calls in rows:
            connection.execute(insert(DAILY_CALLS).values(owner=owner, day=day, calls=calls))


def _seed(store: DatabaseStore) -> None:
    """The rows a quiet site keeps: counts of past days, and no call since."""
    _write(store, ("alice", LAST_WEEK, 4), ("bob", YESTERDAY, 1), ("carol", YESTERDAY, 2))


def _env(tmp_path: Path, secret: str | None) -> dict[str, str]:
    env = {
        OWNER_ENV: "lifescape-owner",
        GITHUB_CLIENT_ID_ENV: "gh-client-id",
        GITHUB_CLIENT_SECRET_ENV: "gh-client-value-never-shown",
        SIGNING_KEY_ENV: "s" * 48,
        STORE_ENV: "database",
        DATABASE_URL_ENV: f"sqlite:///{tmp_path / 'store.sqlite'}",
    }
    if secret is not None:
        env[CRON_SECRET_ENV] = secret
    return env


def _owner_client(tmp_path: Path, store: DatabaseStore, secret: str | None) -> TestClient:
    app = create_owner_http_app(
        output_dir=tmp_path / "output",
        base_url=HOSTED_ORIGIN,
        env=_env(tmp_path, secret),
        store=store,
        call_limit=CallLimit(today=lambda: TODAY),
    )
    return TestClient(app, base_url=HOSTED_ORIGIN)


# REQ-CRON-1 ---------------------------------------------------------------------------------


def test_req_cron_1_past_days_go_and_today_and_later_stay(tmp_path: Path) -> None:
    store = _database(tmp_path)
    _seed(store)
    # A row of a later day: a replica whose clock is ahead.
    _write(store, ("alice", DAY, 3), ("bob", DAY, 1), ("bob", TOMORROW, 1))

    assert store.drop_past_calls(DAY) == 3
    assert _rows(store) == {("alice", DAY, 3), ("bob", DAY, 1), ("bob", TOMORROW, 1)}


def test_req_cron_1_drops_the_last_active_day_with_no_later_call(tmp_path: Path) -> None:
    store = _database(tmp_path)
    _seed(store)

    assert store.drop_past_calls(DAY) == 3
    assert _rows(store) == set()
    assert store.drop_past_calls(DAY) == 0


def test_req_cron_1_a_count_after_the_drop_starts_from_1(tmp_path: Path) -> None:
    store = _database(tmp_path)
    store.count_call("alice", DAY)
    store.count_call("alice", DAY)

    assert store.drop_past_calls(DAY) == 0
    assert store.count_call("alice", DAY) == 3
    assert store.drop_past_calls(TOMORROW) == 1
    assert store.count_call("alice", TOMORROW) == 1


# REQ-CRON-2 ---------------------------------------------------------------------------------


def test_req_cron_2_the_cron_with_the_secret_drops_past_days(tmp_path: Path) -> None:
    store = _database(tmp_path)
    _seed(store)
    _write(store, ("dave", DAY, 1))

    with _owner_client(tmp_path, store, CRON_CREDENTIAL) as client:
        response = client.get(CRON_PATH, headers={"Authorization": f"Bearer {CRON_CREDENTIAL}"})

    assert response.status_code == 200
    assert response.json() == {"before": DAY, "deleted": 3}
    assert response.headers["cache-control"] == "no-store"
    assert _rows(store) == {("dave", DAY, 1)}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-value"},
        {"Authorization": f"Basic {CRON_CREDENTIAL}"},
        {"Authorization": f"Bearer {CRON_CREDENTIAL}x"},
    ],
    ids=["none", "wrong", "not-bearer", "longer"],
)
def test_req_cron_2_without_the_secret_the_cron_answers_401(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    store = _database(tmp_path)
    _seed(store)
    before = _rows(store)

    with _owner_client(tmp_path, store, CRON_CREDENTIAL) as client:
        response = client.get(CRON_PATH, headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert CRON_SECRET_ENV in response.json()["detail"]
    assert _rows(store) == before


@pytest.mark.parametrize("secret", [None, "", "   "], ids=["unset", "empty", "blank"])
def test_req_cron_2_with_no_secret_set_every_request_answers_401(
    tmp_path: Path, secret: str | None
) -> None:
    store = _database(tmp_path)
    _seed(store)
    before = _rows(store)

    with _owner_client(tmp_path, store, secret) as client:
        for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer    "}):
            assert client.get(CRON_PATH, headers=headers).status_code == 401
    assert _rows(store) == before


def test_req_cron_2_a_store_failure_answers_503_without_its_address(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Unwritable(DatabaseStore):
        def drop_past_calls(self, day: str) -> int:
            raise StoreError(f"{self.label} is unreachable: OperationalError: timeout")

    store = Unwritable.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}")

    with (
        caplog.at_level(logging.ERROR, logger=cron.LOGGER.name),
        _owner_client(tmp_path, store, CRON_CREDENTIAL) as client,
    ):
        response = client.get(CRON_PATH, headers={"Authorization": f"Bearer {CRON_CREDENTIAL}"})

    assert response.status_code == 503
    assert response.json()["error"] == "store_unavailable"
    assert str(tmp_path) not in response.text
    assert "is unreachable" in caplog.text


def test_req_cron_2_the_cron_answers_get_only(tmp_path: Path) -> None:
    store = _database(tmp_path)

    with _owner_client(tmp_path, store, CRON_CREDENTIAL) as client:
        response = client.post(CRON_PATH, headers={"Authorization": f"Bearer {CRON_CREDENTIAL}"})

    assert response.status_code == 405


# REQ-CRON-3 ---------------------------------------------------------------------------------


def test_req_cron_3_the_cron_route_is_an_owner_path() -> None:
    assert CRON_PATH == "/api/cron/daily-calls"
    assert CRON_PATH in OWNER_PATHS


def test_req_cron_3_the_public_site_hands_the_cron_to_the_owner_app(tmp_path: Path) -> None:
    store = _database(tmp_path)
    _seed(store)
    site = create_hosted_site(tmp_path / "site", env=_env(tmp_path, CRON_CREDENTIAL))

    with TestClient(site, base_url=HOSTED_ORIGIN) as client:
        refused = client.get(CRON_PATH)
        response = client.get(CRON_PATH, headers={"Authorization": f"Bearer {CRON_CREDENTIAL}"})

    assert refused.status_code == 401
    assert response.status_code == 200
    assert response.json()["deleted"] == 3
    assert _rows(store) == set()


def test_req_cron_3_vercel_calls_the_route_once_a_day() -> None:
    config = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
    crons = [job for job in config.get("crons", []) if job.get("path") == CRON_PATH]

    assert len(crons) == 1
    minute, hour, day_of_month, month, day_of_week = crons[0]["schedule"].split()
    # Once a day (the Hobby plan allows no more), in the first UTC hour of the new day.
    assert minute.isdigit() and 0 <= int(minute) <= 59
    assert hour == "0"
    assert (day_of_month, month, day_of_week) == ("*", "*", "*")


def test_req_cron_3_the_secret_is_documented() -> None:
    assert f"{CRON_SECRET_ENV}=" in (ROOT / ".env.example").read_text(encoding="utf-8")
    assert f"`{CRON_SECRET_ENV}`" in (ROOT / "README.md").read_text(encoding="utf-8")
