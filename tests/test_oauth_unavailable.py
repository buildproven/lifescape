"""BUI-2460: two failures of ``oauth.py`` that answered 500 instead of a clean refusal.

REQ-2460-1: when the spent-grant record is unreachable, ``/token`` answers 503
``temporarily_unavailable`` (not 500), for an authorization code and for a refresh token.
REQ-2460-2: when ``getaddrinfo`` rejects a client-ID host with ``UnicodeError`` (an empty or
over-long label, which ``cimd_client_id`` accepts), the authorization request is refused as
``invalid_client`` (400) like any host that does not resolve.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Awaitable, Callable

import anyio
import httpx2
import pytest
from starlette.applications import Starlette
from test_oauth import BASE, ENV, GitHubStub, _code_from, _exchange, _http, _sign_in
from test_oauth_cimd import Web, _authorize, _refused, _run

from lifescape import oauth
from lifescape.oauth import (
    OAuthSettings,
    OwnerAuthorizationServer,
    PublicAddressTransport,
    cimd_client_id,
)
from lifescape.store import StoreError, StoreUnavailableError


class SwitchedLedger:
    """A grant record that works until ``down`` is set, then fails as an unreachable database."""

    def __init__(self, failure: StoreError) -> None:
        self.down = False
        self.failure = failure
        self.spent: set[str] = set()

    def claim_grant(self, grant_id: str, expires_at: float) -> bool:
        if self.down:
            raise self.failure
        if grant_id in self.spent:
            return False
        self.spent.add(grant_id)
        return True


def _app(ledger: SwitchedLedger) -> Starlette:
    server = OwnerAuthorizationServer(
        OAuthSettings.from_env(ENV),
        issuer=BASE,
        resource=BASE,
        grants=ledger,
        github_transport=GitHubStub().transport(),
    )
    return Starlette(routes=server.routes())


def _run_app[T](app: Starlette, body: Callable[[httpx2.AsyncClient], Awaitable[T]]) -> T:
    async def main() -> T:
        async with _http(app) as client:
            return await body(client)

    return anyio.run(main)


def _assert_unavailable(response: httpx2.Response, secret_text: str) -> None:
    assert response.status_code == 503, response.text
    assert response.json()["error"] == "temporarily_unavailable"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["retry-after"] == "5"
    assert "access_token" not in response.json()
    assert secret_text not in response.text


@pytest.mark.parametrize("failure_type", [StoreError, StoreUnavailableError])
def test_req_2460_1_an_unreachable_record_answers_503_for_a_code(
    failure_type: type[StoreError],
) -> None:
    host_detail = "db-host.internal:5432 user=owner"
    ledger = SwitchedLedger(failure_type(f"database store is unreachable: {host_detail}"))

    async def body(client: httpx2.AsyncClient) -> tuple[httpx2.Response, httpx2.Response]:
        registered, callback = await _sign_in(client)
        code = _code_from(callback)
        ledger.down = True
        outage = await _exchange(client, registered, code)
        ledger.down = False
        return outage, await _exchange(client, registered, code)

    outage, retried = _run_app(_app(ledger), body)
    _assert_unavailable(outage, "db-host.internal")
    # The outage did not spend the code: the same code works once the record is back.
    assert retried.status_code == 200, retried.text
    assert "access_token" in retried.json()


def test_req_2460_1_an_unreachable_record_answers_503_for_a_refresh_token() -> None:
    ledger = SwitchedLedger(StoreUnavailableError("database store is unreachable: db-host"))

    async def body(client: httpx2.AsyncClient) -> tuple[httpx2.Response, httpx2.Response]:
        registered, callback = await _sign_in(client)
        tokens = (await _exchange(client, registered, _code_from(callback))).json()
        form = {
            "grant_type": "refresh_token",
            "client_id": registered["client_id"],
            "refresh_token": tokens["refresh_token"],
        }
        ledger.down = True
        outage = await client.post("/token", data=form)
        ledger.down = False
        return outage, await client.post("/token", data=form)

    outage, retried = _run_app(_app(ledger), body)
    _assert_unavailable(outage, "db-host")
    assert retried.status_code == 200, retried.text


def test_req_2460_1_a_replayed_code_is_still_invalid_grant_not_unavailable() -> None:
    ledger = SwitchedLedger(StoreUnavailableError("unreachable"))

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        registered, callback = await _sign_in(client)
        code = _code_from(callback)
        assert (await _exchange(client, registered, code)).status_code == 200
        return await _exchange(client, registered, code)

    replay = _run_app(_app(ledger), body)
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"


def test_req_2460_1_the_ledger_stub_behaves_as_the_tests_assume() -> None:
    """Guards the stub: a first claim is True, a repeat is False, an outage raises."""
    ledger = SwitchedLedger(StoreUnavailableError("unreachable"))
    later = time.time() + 60
    assert ledger.claim_grant("code:a", later) is True
    assert ledger.claim_grant("code:a", later) is False
    ledger.down = True
    with pytest.raises(StoreUnavailableError):
        ledger.claim_grant("code:b", later)


# ------------------------------------------------------------------ REQ-2460-2

LONG_LABEL_URL = "https://" + "a" * 64 + ".example/client.json"
EMPTY_LABEL_URL = "https://a..example/client.json"


@pytest.mark.parametrize("client_id", [LONG_LABEL_URL, EMPTY_LABEL_URL])
def test_req_2460_2_the_client_ids_reach_the_resolver(client_id: str) -> None:
    """The precondition: ``cimd_client_id`` accepts these, so the transport must refuse them."""
    assert cimd_client_id(client_id)


@pytest.mark.parametrize("client_id", [LONG_LABEL_URL, EMPTY_LABEL_URL])
def test_req_2460_2_the_real_resolver_failure_is_refused_as_invalid_client(
    client_id: str,
) -> None:
    """With the real ``getaddrinfo`` (an ``idna`` ``UnicodeError``), not a stub."""
    web = Web()
    server = OwnerAuthorizationServer(
        OAuthSettings.from_env(ENV),
        issuer=BASE,
        resource=BASE,
        github_transport=web.transport(),
        metadata_transport=PublicAddressTransport(web.transport()),
    )

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client, client_id)

    _refused(_run(Starlette(routes=server.routes()), body), "invalid_client")
    assert web.seen == []


def test_req_2460_2_a_unicode_error_from_the_resolver_is_a_client_metadata_error() -> None:
    async def failing(host: str, port: int) -> list[str]:
        raise UnicodeError("label too long")

    transport = PublicAddressTransport(resolve=failing)

    async def fetch() -> None:
        await transport.handle_async_request(httpx2.Request("GET", LONG_LABEL_URL))

    with pytest.raises(oauth.ClientMetadataError) as caught:
        anyio.run(fetch)
    assert caught.value.error == "invalid_client"
    assert "does not resolve" in caught.value.message


def test_req_2460_2_a_gaierror_is_still_refused() -> None:
    async def missing(host: str, port: int) -> list[str]:
        raise socket.gaierror(socket.EAI_NONAME, "not known")

    transport = PublicAddressTransport(resolve=missing)

    async def fetch() -> None:
        await transport.handle_async_request(
            httpx2.Request("GET", "https://claude.example/client.json")
        )

    with pytest.raises(oauth.ClientMetadataError, match="does not resolve"):
        anyio.run(fetch)
