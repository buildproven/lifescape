"""BUI-2556: authorization responses carry ``iss`` (RFC 9207) and the metadata advertises it.

Per https://developers.openai.com/apps-sdk/build/auth, ChatGPT uses its stable redirect
``https://chatgpt.com/connector_platform_oauth_redirect`` only when the server sets
``authorization_response_iss_parameter_supported``.

- REQ-ISS-1: the authorization-server metadata sets
  ``authorization_response_iss_parameter_supported`` to true.
- REQ-ISS-2: the redirect that returns the authorization code carries ``iss`` equal to the
  metadata ``issuer``, next to ``code`` and the client's ``state``.
- REQ-ISS-3: an authorization error redirect to the client carries ``iss`` too, and an error
  page that is not a redirect does not.
"""

from __future__ import annotations

from pathlib import Path

import httpx2
from test_oauth import (
    BASE,
    CLIENT_STATE,
    GITHUB_CALLBACK_PATH,
    _app,
    _authorize,
    _query,
    _register,
    _run,
)

CHATGPT_STABLE = "https://chatgpt.com/connector_platform_oauth_redirect"


def test_req_iss_1_metadata_advertises_iss_support(tmp_path: Path) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await client.get("/.well-known/oauth-authorization-server")

    metadata = _run(_app(tmp_path), body).json()
    assert metadata["authorization_response_iss_parameter_supported"] is True
    assert metadata["issuer"] == BASE


def test_req_iss_2_code_redirect_returns_iss(tmp_path: Path) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        registered = await _register(client, CHATGPT_STABLE)
        start = await _authorize(client, registered["client_id"], CHATGPT_STABLE, resource=BASE)
        assert start.status_code == 302, start.text
        github_state = _query(start.headers["location"])["state"]
        return await client.get(
            GITHUB_CALLBACK_PATH, params={"code": "gh-code", "state": github_state}
        )

    callback = _run(_app(tmp_path), body)
    assert callback.status_code == 302
    query = _query(callback.headers["location"])
    assert callback.headers["location"].startswith(f"{CHATGPT_STABLE}?")
    assert query["iss"] == BASE
    assert query["state"] == CLIENT_STATE
    assert query["code"]


def test_req_iss_3_error_redirect_returns_iss(tmp_path: Path) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        registered = await _register(client, CHATGPT_STABLE)
        return await _authorize(
            client, registered["client_id"], CHATGPT_STABLE, resource="https://other-mcp.example"
        )

    response = _run(_app(tmp_path), body)
    assert response.status_code == 302
    query = _query(response.headers["location"])
    assert query["error"] == "invalid_target"
    assert query["iss"] == BASE
    assert query["state"] == CLIENT_STATE


def test_req_iss_3_error_without_a_valid_redirect_is_not_a_redirect(tmp_path: Path) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        registered = await _register(client, CHATGPT_STABLE)
        return await _authorize(
            client, registered["client_id"], "https://chatgpt.com/connector/oauth/other"
        )

    response = _run(_app(tmp_path), body)
    assert response.status_code == 400
    assert "location" not in response.headers
    assert "iss" not in response.json()
