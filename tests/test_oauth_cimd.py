"""BUI-2361: the authorization server accepts Client ID Metadata Documents (CIMD).

MCP 2026-07-28 deprecates Dynamic Client Registration for CIMD: the client ID is an ``https`` URL,
and the server fetches the JSON document at that URL to learn the client's redirects. claude.ai
uses CIMD only when the server metadata advertises it and the ``none`` token auth method.

Each test drives the authorization-server routes in process (httpx2 ``ASGITransport``). The
metadata document and GitHub are stubs (httpx2 ``MockTransport``), so no test reaches the network.
Requirement IDs: REQ-CIMD-1 metadata, REQ-CIMD-2 fetch and accept, REQ-CIMD-3 refuse without a
redirect, REQ-CIMD-4 public client at ``/token``.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx2
import pytest
from starlette.applications import Starlette

from lifescape import oauth
from lifescape.oauth import (
    CIMD_MAX_BYTES,
    GITHUB_CALLBACK_PATH,
    GITHUB_CLIENT_ID_ENV,
    GITHUB_CLIENT_SECRET_ENV,
    OWNER_ENV,
    SIGNING_KEY_ENV,
    OAuthSettings,
    OwnerAuthorizationServer,
    PublicAddressTransport,
    cimd_client_id,
)

BASE = "https://lifescape.example"
OWNER = "lifescape-owner"
ENV = {
    OWNER_ENV: OWNER,
    GITHUB_CLIENT_ID_ENV: "gh-client-id",
    GITHUB_CLIENT_SECRET_ENV: "gh-client-" + "value",
    SIGNING_KEY_ENV: "k" * 48,
}
CLIENT_URL = "https://claude.example/oauth/mcp-client-metadata"
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64
CLIENT_STATE = "claude-state-123"


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _document(**changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "client_id": CLIENT_URL,
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_CALLBACK, "http://localhost/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    document.update(changes)
    return {name: value for name, value in document.items() if value is not None}


Handler = Callable[[httpx2.Request], httpx2.Response]


@dataclass
class Web:
    """GitHub's token exchange and ``/user`` lookup, and the client's metadata document."""

    document: Handler = field(default=lambda request: httpx2.Response(200, json=_document()))
    seen: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url == "https://github.com/login/oauth/access_token":
            return httpx2.Response(200, json={"access_token": "gh-pass", "token_type": "bearer"})
        if request.url == "https://api.github.com/user":
            return httpx2.Response(200, json={"login": OWNER, "id": 1})
        self.seen.append(request)
        return self.document(request)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)


def _app(web: Web) -> Starlette:
    server = OwnerAuthorizationServer(
        OAuthSettings.from_env(ENV),
        issuer=BASE,
        resource=BASE,
        github_transport=web.transport(),
        metadata_transport=web.transport(),
    )
    return Starlette(routes=server.routes())


def _run[T](app: Starlette, body: Callable[[httpx2.AsyncClient], Awaitable[T]]) -> T:
    async def main() -> T:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=BASE) as client:
            return await body(client)

    return anyio.run(main)


def _query(url: str) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}


async def _authorize(
    client: httpx2.AsyncClient,
    client_id: str = CLIENT_URL,
    redirect: str | None = CLAUDE_CALLBACK,
    *,
    method: str = "GET",
) -> httpx2.Response:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "code_challenge": _challenge(VERIFIER),
        "code_challenge_method": "S256",
        "state": CLIENT_STATE,
    }
    if redirect is not None:
        params["redirect_uri"] = redirect
    if method == "POST":
        return await client.post("/authorize", data=params)
    return await client.get("/authorize", params=params)


async def _code(client: httpx2.AsyncClient, redirect: str = CLAUDE_CALLBACK) -> str:
    start = await _authorize(client, redirect=redirect)
    assert start.status_code == 302, start.text
    assert start.headers["location"].startswith("https://github.com/login/oauth/authorize?")
    github_state = _query(start.headers["location"])["state"]
    callback = await client.get(
        GITHUB_CALLBACK_PATH, params={"code": "gh-code", "state": github_state}
    )
    assert callback.status_code == 302, callback.text
    location = callback.headers["location"]
    assert location.startswith(f"{redirect}?")
    returned = _query(location)
    assert returned["state"] == CLIENT_STATE
    return returned["code"]


async def _exchange(
    client: httpx2.AsyncClient,
    code: str,
    *,
    verifier: str = VERIFIER,
    redirect: str = CLAUDE_CALLBACK,
    client_id: str = CLIENT_URL,
) -> httpx2.Response:
    form = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect,
    }
    return await client.post("/token", data=form)


def _refused(response: httpx2.Response, *errors: str) -> None:
    """An error answer to the browser that never redirects to the requested URI."""
    assert response.status_code == 400, response.text
    assert "location" not in response.headers
    assert any(error in response.text for error in errors), response.text
    assert "set-cookie" not in response.headers


# ------------------------------------------------------------------ REQ-CIMD-1


def test_req_cimd_1_metadata_advertises_cimd_and_keeps_registration() -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await client.get("/.well-known/oauth-authorization-server")

    metadata = _run(_app(Web()), body).json()
    assert metadata["client_id_metadata_document_supported"] is True
    assert "none" in metadata["token_endpoint_auth_methods_supported"]
    assert metadata["registration_endpoint"] == f"{BASE}/register"


# ------------------------------------------------------------------ REQ-CIMD-2


def test_req_cimd_2_valid_document_completes_authorize_then_token() -> None:
    web = Web()

    async def body(client: httpx2.AsyncClient) -> tuple[httpx2.Response, httpx2.Response]:
        code = await _code(client)
        issued = await _exchange(client, code)
        refresh = issued.json()["refresh_token"]
        refreshed = await client.post(
            "/token",
            data={"grant_type": "refresh_token", "client_id": CLIENT_URL, "refresh_token": refresh},
        )
        return issued, refreshed

    issued, refreshed = _run(_app(web), body)
    assert issued.status_code == 200, issued.text
    assert issued.json()["access_token"]
    assert refreshed.status_code == 200, refreshed.text
    assert [str(request.url) for request in web.seen] == [CLIENT_URL]
    assert web.seen[0].method == "GET"


def test_req_cimd_2_post_authorize_fetches_the_document_too() -> None:
    web = Web()

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client, method="POST")

    response = _run(_app(web), body)
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith("https://github.com/login/oauth/authorize?")
    assert len(web.seen) == 1


def test_req_cimd_2_loopback_redirect_matches_whatever_its_port() -> None:
    async def body(client: httpx2.AsyncClient) -> str:
        return await _code(client, redirect="http://localhost:53682/callback")

    assert _run(_app(Web()), body)


def test_req_cimd_2_https_redirect_to_the_document_is_followed() -> None:
    moved = "https://cdn.claude.example/client.json"

    def document(request: httpx2.Request) -> httpx2.Response:
        if request.url == CLIENT_URL:
            return httpx2.Response(301, headers={"location": moved})
        return httpx2.Response(200, json=_document())

    web = Web(document=document)

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    response = _run(_app(web), body)
    assert response.status_code == 302, response.text
    assert [str(request.url) for request in web.seen] == [CLIENT_URL, moved]


def test_req_cimd_2_omitted_redirect_uses_the_documents_only_redirect() -> None:
    web = Web(
        document=lambda request: httpx2.Response(
            200, json=_document(redirect_uris=[CLAUDE_CALLBACK])
        )
    )

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client, redirect=None)

    response = _run(_app(web), body)
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith("https://github.com/login/oauth/authorize?")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (CLIENT_URL, True),
        ("https://claude.example:8443/client.json?v=1", True),
        ("http://claude.example/client.json", False),
        ("https://claude.example", False),
        ("https://claude.example/", False),
        ("https://claude.example/a/../client.json", False),
        ("https://claude.example/./client.json", False),
        ("https://claude.example/client.json#x", False),
        ("https://claude.example/client.json#", False),
        ("https://user@claude.example/client.json", False),
        ("https://127.0.0.1/client.json", False),
        ("https://[::1]/client.json", False),
        ("https://localhost/client.json", False),
        ("https://metadata/client.json", False),
        ("https://claude.example:99999/client.json", False),
        # A signed DCR client ID (a JWT's three dot-separated parts) is not a URL.
        (".".join(["header", "claims", "signature"]), False),
    ],
)
def test_req_cimd_2_client_id_is_a_metadata_url_only_with_https_host_and_path(
    value: str, expected: bool
) -> None:
    assert cimd_client_id(value) is expected


# ------------------------------------------------------------------ REQ-CIMD-3


def _json(document: Mapping[str, Any]) -> Handler:
    return lambda request: httpx2.Response(200, json=dict(document))


def _timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("timed out", request=request)


def _unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("refused", request=request)


def _oversize(request: httpx2.Request) -> httpx2.Response:
    padding = "x" * CIMD_MAX_BYTES
    return httpx2.Response(200, content=json.dumps(_document(client_uri=padding)).encode())


def _oversize_chunked(request: httpx2.Request) -> httpx2.Response:
    body = json.dumps(_document(client_uri="x" * CIMD_MAX_BYTES)).encode()

    async def chunks() -> AsyncIterator[bytes]:
        for index in range(0, len(body), 4096):
            yield body[index : index + 4096]

    # Streamed with no Content-Length, so only the running count can stop it.
    return httpx2.Response(200, content=chunks())


@pytest.mark.parametrize(
    "document",
    [
        _json(_document(client_id="https://other.example/oauth/mcp-client-metadata")),
        _json(_document(client_id=CLIENT_URL + "/")),
        _json(_document(client_id=None)),
        _json(_document(client_name=None)),
        _json(_document(redirect_uris=[])),
        _json(_document(redirect_uris="https://claude.ai/api/mcp/auth_callback")),
        _json(_document(redirect_uris=["https://attacker.example/callback"])),
        _json(_document(token_endpoint_auth_method="private_key_jwt")),
        _oversize,
        _oversize_chunked,
        _timeout,
        _unreachable,
        lambda request: httpx2.Response(404, json={"error": "missing"}),
        lambda request: httpx2.Response(200, text="not json"),
        lambda request: httpx2.Response(200, json=["not", "an", "object"]),
        lambda request: httpx2.Response(
            302, headers={"location": "http://claude.example/client.json"}
        ),
        lambda request: httpx2.Response(302, headers={"location": "https://127.0.0.1/c.json"}),
        lambda request: httpx2.Response(302, headers={"location": CLIENT_URL}),
    ],
    ids=[
        "mismatched-client-id",
        "client-id-not-exact",
        "no-client-id",
        "no-client-name",
        "no-redirects",
        "redirects-not-a-list",
        "only-foreign-redirects",
        "confidential-auth-method",
        "oversize",
        "oversize-chunked",
        "fetch-timeout",
        "unreachable",
        "not-found",
        "not-json",
        "not-an-object",
        "redirect-to-http",
        "redirect-to-ip-literal",
        "redirect-loop",
    ],
)
def test_req_cimd_3_bad_document_is_refused_without_a_redirect(document: Handler) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    _refused(_run(_app(Web(document=document)), body), "invalid_client")


@pytest.mark.parametrize(
    "redirect",
    [
        "https://attacker.example/callback",
        CLAUDE_CALLBACK + "/",
        "https://claude.ai/api/mcp/auth_callback?x=1",
        "http://127.0.0.1:53682/callback",
        "http://localhost:53682/other",
    ],
)
def test_req_cimd_3_redirect_not_in_the_document_is_refused_without_a_redirect(
    redirect: str,
) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client, redirect=redirect)

    _refused(_run(_app(Web()), body), "invalid_request")


def test_req_cimd_3_listed_but_disallowed_redirect_is_refused() -> None:
    """A document cannot widen the redirects this server sends codes to."""
    foreign = "https://attacker.example/callback"
    web = Web(document=_json(_document(redirect_uris=[CLAUDE_CALLBACK, foreign])))

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client, redirect=foreign)

    _refused(_run(_app(web), body), "invalid_request")


def test_req_cimd_3_non_https_client_id_is_refused_without_a_fetch() -> None:
    web = Web()

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client, client_id="http://claude.example/client.json")

    _refused(_run(_app(web), body), "invalid_request", "invalid_client")
    assert web.seen == []


# ------------------------------------------------------------------ REQ-CIMD-4


def test_req_cimd_4_token_treats_the_client_as_public_and_checks_pkce() -> None:
    web = Web()

    async def body(client: httpx2.AsyncClient) -> tuple[httpx2.Response, httpx2.Response]:
        wrong = await _exchange(client, await _code(client), verifier="w" * 64)
        other = await _exchange(
            client, await _code(client), client_id="https://other.example/client.json"
        )
        return wrong, other

    wrong, other = _run(_app(web), body)
    assert wrong.status_code == 400
    assert wrong.json()["error"] == "invalid_grant"
    assert other.status_code == 400
    assert other.json()["error"] == "invalid_grant"
    # /token proves the client with the signed code and PKCE; it does not fetch the document.
    assert [str(request.url) for request in web.seen] == [CLIENT_URL, CLIENT_URL]


def test_req_cimd_4_token_ignores_a_client_secret_for_a_public_client() -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        code = await _code(client)
        return await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "client_id": CLIENT_URL,
                "client_secret": "any-" + "value",
                "code": code,
                "code_verifier": VERIFIER,
                "redirect_uri": CLAUDE_CALLBACK,
            },
        )

    response = _run(_app(Web()), body)
    assert response.status_code == 200, response.text


def test_req_cimd_4_get_client_for_an_unverified_url_has_no_redirects() -> None:
    server = OwnerAuthorizationServer(OAuthSettings.from_env(ENV), issuer=BASE, resource=BASE)

    async def lookup() -> Any:
        return await server.get_client(CLIENT_URL)

    client = anyio.run(lookup)
    assert client is not None
    assert client.token_endpoint_auth_method == "none"
    assert client.client_secret is None
    assert client.redirect_uris is None
    assert set(client.grant_types) == {"authorization_code", "refresh_token"}


# ------------------------------------------- REQ-CIMD-3 review: parse depth and SSRF


def test_req_cimd_3_deeply_nested_document_is_refused_without_a_redirect() -> None:
    """Nesting past the JSON parser's limit raises RecursionError, inside the size cap."""
    nested = b"[" * 40000
    assert len(nested) <= CIMD_MAX_BYTES
    web = Web(document=lambda request: httpx2.Response(200, content=nested))

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    _refused(_run(_app(web), body), "invalid_client")


PUBLIC_V4 = "93.184.215.14"
PUBLIC_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"


def _resolver(table: Mapping[str, list[str]]) -> Callable[[str, int], Awaitable[list[str]]]:
    async def resolve(host: str, port: int) -> list[str]:
        assert port == 443
        if host not in table:
            raise socket.gaierror(socket.EAI_NONAME, "not known")
        return table[host]

    return resolve


def _guarded_app(web: Web, table: Mapping[str, list[str]]) -> Starlette:
    server = OwnerAuthorizationServer(
        OAuthSettings.from_env(ENV),
        issuer=BASE,
        resource=BASE,
        github_transport=web.transport(),
        metadata_transport=PublicAddressTransport(web.transport(), _resolver(table)),
    )
    return Starlette(routes=server.routes())


@pytest.mark.parametrize(
    "addresses",
    [
        ["10.0.0.1"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["192.168.1.10"],
        ["100.64.0.1"],
        ["0.0.0.0"],
        ["::1"],
        ["fe80::1"],
        ["fd00::1"],
        ["::ffff:10.0.0.1"],
        ["224.0.0.1"],
        [PUBLIC_V4, "10.0.0.1"],
        [],
    ],
    ids=[
        "private-10",
        "loopback",
        "link-local-metadata",
        "private-192",
        "shared-cgnat",
        "unspecified",
        "loopback-v6",
        "link-local-v6",
        "unique-local-v6",
        "mapped-private",
        "multicast",
        "one-private-of-two",
        "no-address",
    ],
)
def test_req_cimd_3_host_resolving_to_a_non_public_address_is_refused_before_connecting(
    addresses: list[str],
) -> None:
    web = Web()

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    response = _run(_guarded_app(web, {"claude.example": addresses}), body)
    _refused(response, "invalid_client")
    assert "not public" in response.text
    assert web.seen == []


def test_req_cimd_3_host_that_does_not_resolve_is_refused() -> None:
    web = Web()

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    _refused(_run(_guarded_app(web, {}), body), "invalid_client")
    assert web.seen == []


def test_req_cimd_3_redirect_to_a_host_resolving_privately_is_refused() -> None:
    moved = "https://internal.claude.example/client.json"

    def document(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(301, headers={"location": moved})

    web = Web(document=document)
    table = {"claude.example": [PUBLIC_V4], "internal.claude.example": ["10.1.2.3"]}

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    _refused(_run(_guarded_app(web, table), body), "invalid_client")
    assert len(web.seen) == 1


@pytest.mark.parametrize("address", [PUBLIC_V4, PUBLIC_V6])
def test_req_cimd_2_fetch_connects_to_the_checked_address_with_the_host_name(
    address: str,
) -> None:
    web = Web()

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    response = _run(_guarded_app(web, {"claude.example": [address]}), body)
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith("https://github.com/login/oauth/authorize?")
    [request] = web.seen
    assert request.url.host == address
    assert request.url.path == "/oauth/mcp-client-metadata"
    assert request.headers["host"] == "claude.example"
    assert request.extensions["sni_hostname"] == "claude.example"


def test_req_cimd_3_default_fetch_checks_the_resolved_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without an injected transport the server still refuses a private address."""
    resolved: list[str] = []

    async def private(host: str, port: int) -> list[str]:
        resolved.append(host)
        return ["10.0.0.1"]

    monkeypatch.setattr(oauth, "_resolve", private)
    server = OwnerAuthorizationServer(OAuthSettings.from_env(ENV), issuer=BASE, resource=BASE)

    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await _authorize(client)

    _refused(_run(Starlette(routes=server.routes()), body), "invalid_client")
    assert resolved == ["claude.example"]


def test_req_cimd_3_resolve_returns_every_address_of_a_host() -> None:
    async def lookup() -> list[str]:
        return await oauth._resolve("localhost", 443)

    addresses = anyio.run(lookup)
    assert addresses
    assert all(ipaddress.ip_address(address).is_loopback for address in addresses)
