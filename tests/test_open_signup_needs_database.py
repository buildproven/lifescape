"""BUI-2673: open signup is refused on a store that cannot keep users apart."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
from test_oauth_open_signup import BASE, ENV, OPEN_ENV

from lifescape.mcp_http import create_owner_http_app
from lifescape.oauth import SIGNUP_ENV
from lifescape.store import STORE_ENV, LocalStore, Store, StoreConfigError
from lifescape.store_db import DatabaseStore


def _build(tmp_path: Path, env: Mapping[str, str], store: Store | None) -> None:
    create_owner_http_app(output_dir=tmp_path / "output", base_url=BASE, env=env, store=store)


@pytest.mark.parametrize("given", [True, False], ids=["passed-in", "from-env"])
def test_bui_2673_open_signup_on_the_local_store_stops_the_server(
    tmp_path: Path, given: bool
) -> None:
    store = LocalStore(tmp_path / "output") if given else None

    with pytest.raises(StoreConfigError) as raised:
        _build(tmp_path, OPEN_ENV, store)

    assert SIGNUP_ENV in str(raised.value)
    assert f"{STORE_ENV}=database" in str(raised.value)


def test_bui_2673_owner_only_still_runs_on_the_local_store(tmp_path: Path) -> None:
    _build(tmp_path, ENV, LocalStore(tmp_path / "output"))


def test_bui_2673_open_signup_runs_on_the_database_store(tmp_path: Path) -> None:
    _build(tmp_path, OPEN_ENV, DatabaseStore.from_url(f"sqlite:///{tmp_path / 'store.sqlite'}"))
