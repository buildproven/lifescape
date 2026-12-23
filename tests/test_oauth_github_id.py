"""BUI-2773: hosted users are keyed by GitHub's numeric account ID, not by their login.

GitHub lets anyone claim a login its holder gave up, so a login does not name one person. The
owner keeps the exact ``OWNER_GITHUB_LOGIN`` value as ``sub`` (the owner's saved rows use it) and
can be pinned to one account with ``OWNER_GITHUB_ID``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from mcp import Client
from mcp_types import CallToolResult
from test_oauth import GitHubStub, _sign_in
from test_oauth_open_signup import (
    BASE,
    ENV,
    OPEN_ENV,
    OWNER,
    VISITOR,
    _as_signed_in,
    _database,
    _http,
    _initialize_status,
    _sub,
    _tokens,
)

from lifescape.mcp_http import create_owner_http_app
from lifescape.oauth import OWNER_ID_ENV, OAuthConfigError, OAuthSettings, OwnerAuthorizationServer
from lifescape.store import RunReportIndex
from lifescape.store_db import DatabaseStore

RUN = "d" * 16
OWNER_ID = 4242
PINNED_ENV = {**OPEN_ENV, OWNER_ID_ENV: str(OWNER_ID)}


def _app(
    tmp_path: Path,
    login: str,
    account: int,
    env: Mapping[str, str] = OPEN_ENV,
    store: DatabaseStore | None = None,
) -> Any:
    return create_owner_http_app(
        output_dir=tmp_path / "output",
        base_url=BASE,
        env=env,
        github_transport=GitHubStub(login=login, account=account).transport(),
        store=_database(tmp_path) if store is None else store,
    )


def _signed_in_sub(app: Any) -> str:
    async def main() -> str:
        async with _http(app) as client:
            return _sub((await _tokens(client))["access_token"])

    return anyio.run(main)


def _save_run(store: DatabaseStore, user: str) -> None:
    store.save_run_index(
        RunReportIndex(
            run_id=RUN, reports={}, sha256={}, contents={"markdown": f"report of {user}"}
        ),
        user=user,
    )


def _export_as(app: Any) -> tuple[str, CallToolResult]:
    async def body(client: Client) -> CallToolResult:
        return await client.call_tool("export_report", {"run_id": RUN})

    return _as_signed_in(app, body)


def test_bui_2773_a_renamed_user_keeps_the_same_sub_and_records(tmp_path: Path) -> None:
    store = _database(tmp_path)
    first = _signed_in_sub(_app(tmp_path, VISITOR, 77, store=store))
    _save_run(store, first)

    renamed, exported = _export_as(_app(tmp_path, "new-name", 77, store=store))

    assert first == renamed == "github:77"
    assert not exported.is_error


def test_bui_2773_a_reclaimed_login_does_not_read_the_first_holders_records(
    tmp_path: Path,
) -> None:
    store = _database(tmp_path)
    _save_run(store, _signed_in_sub(_app(tmp_path, VISITOR, 77, store=store)))

    sub, exported = _export_as(_app(tmp_path, VISITOR, 78, store=store))

    assert sub == "github:78"
    assert exported.is_error


def test_bui_2773_the_owners_saved_login_keyed_records_still_load(tmp_path: Path) -> None:
    store = _database(tmp_path)
    _save_run(store, OWNER)

    for env in (OPEN_ENV, PINNED_ENV):
        sub, exported = _export_as(_app(tmp_path, OWNER.lower(), OWNER_ID, env, store))
        assert sub == OWNER
        assert not exported.is_error


def test_bui_2773_a_legacy_login_keyed_row_is_not_given_to_whoever_holds_the_login(
    tmp_path: Path,
) -> None:
    """The row does not say which account saved it, so nobody signing in may claim it."""
    store = _database(tmp_path)
    _save_run(store, VISITOR.lower())

    _, exported = _export_as(_app(tmp_path, VISITOR, 78, store=store))

    assert exported.is_error
    assert store.get_run_index(RUN, user=VISITOR.lower()) is not None


def test_bui_2773_a_token_keyed_by_login_stops_working(tmp_path: Path) -> None:
    server = OwnerAuthorizationServer(OAuthSettings.from_env(OPEN_ENV), issuer=BASE, resource=BASE)
    legacy = server._issue("client", ["lifescape"], subject=VISITOR.lower())
    current = server._issue("client", ["lifescape"], subject="github:77")

    assert _initialize_status(tmp_path, OPEN_ENV, legacy.access_token) == 401
    assert _initialize_status(tmp_path, OPEN_ENV, current.access_token) == 200


def test_bui_2773_a_reclaimed_owner_login_is_a_visitor_when_the_owner_id_is_set(
    tmp_path: Path,
) -> None:
    assert _signed_in_sub(_app(tmp_path, OWNER, 99, PINNED_ENV)) == "github:99"
    assert _signed_in_sub(_app(tmp_path, "renamed-owner", OWNER_ID, PINNED_ENV)) == OWNER


def test_bui_2773_a_reclaimed_owner_login_is_refused_while_signup_is_closed(
    tmp_path: Path,
) -> None:
    async def main() -> httpx2.Response:
        app = _app(tmp_path, OWNER, 99, {**ENV, OWNER_ID_ENV: str(OWNER_ID)})
        async with _http(app) as client:
            _, callback = await _sign_in(client)
            return callback

    assert anyio.run(main).status_code == 403


@pytest.mark.parametrize("value", ["octocat", "0", "-1", "1.5"])
def test_bui_2773_an_unusable_owner_id_stops_the_server_naming_it(value: str) -> None:
    with pytest.raises(OAuthConfigError) as raised:
        OAuthSettings.from_env({**ENV, OWNER_ID_ENV: value})

    assert raised.value.invalid == (OWNER_ID_ENV,)


@pytest.mark.parametrize("account", ["null", '"77"', "true", "0", "-3", "1.5"])
def test_bui_2773_an_answer_without_a_usable_id_is_502_and_no_code(
    tmp_path: Path, account: str
) -> None:
    async def main() -> httpx2.Response:
        github = GitHubStub(user_text=f'{{"login": "{VISITOR}", "id": {account}}}')
        app = create_owner_http_app(
            output_dir=tmp_path / "output",
            base_url=BASE,
            env=OPEN_ENV,
            github_transport=github.transport(),
            store=_database(tmp_path),
        )
        async with _http(app) as client:
            _, callback = await _sign_in(client)
            return callback

    callback = anyio.run(main)

    assert callback.status_code == 502
    assert "location" not in callback.headers
