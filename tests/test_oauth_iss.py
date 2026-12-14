"""BUI-2557: every authorization response names its issuer (RFC 9207), so ChatGPT keeps its
stable redirect.

The OpenAI Apps SDK auth doc (developers.openai.com/apps-sdk/build/auth, read 2026-11-23) says
ChatGPT uses the per-connector ``/connector/oauth/{callback_id}`` redirect unless the server
advertises ``authorization_response_iss_parameter_supported`` and returns ``iss``.

- REQ-ISS-1: the server metadata sets ``authorization_response_iss_parameter_supported`` to true.
- REQ-ISS-2: the redirect that returns a code to the client carries ``iss`` equal to the
  metadata ``issuer``, once, for Claude and for both ChatGPT redirect forms.
- REQ-ISS-3: every error redirect back to the client carries the same ``iss`` and keeps the
  other parameters as they were (an empty ``state`` included); the redirect to GitHub and the
  refusals that do not redirect get no ``iss``.

The flows reuse the in-process app and GitHub stub of ``tests/test_oauth.py``.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx2
import pytest
from test_oauth import (
    BASE,
    CLAUDE_CALLBACK,
    CLIENT_STATE,
    GITHUB_CALLBACK_PATH,
    _app,
    _authorize,
    _code_from,
    _query,
    _register,
    _run,
)

CHATGPT_STABLE = "https://chatgpt.com/connector_platform_oauth_redirect"
CHATGPT_CALLBACK = "https://chatgpt.com/connector/oauth/cb_6f1A-2.x~9"


def _issuer(tmp_path: Path) -> str:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await client.get("/.well-known/oauth-authorization-server")

    response = _run(_app(tmp_path), body)
    assert response.status_code == 200, response.text
    issuer: str = response.json()["issuer"]
    return issuer


# ---------------------------------------------------------------- REQ-ISS-1


def test_req_iss_1_metadata_advertises_the_iss_parameter(tmp_path: Path) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        return await client.get("/.well-known/oauth-authorization-server")

    metadata = _run(_app(tmp_path), body).json()
    assert metadata["authorization_response_iss_parameter_supported"] is True
    assert metadata["issuer"] == BASE


# ---------------------------------------------------------------- REQ-ISS-2


@pytest.mark.parametrize(
    "redirect",
    [CLAUDE_CALLBACK, CHATGPT_STABLE, CHATGPT_CALLBACK],
    ids=["claude", "chatgpt-stable", "chatgpt-callback-id"],
)
def test_req_iss_2_the_code_redirect_carries_the_issuer(tmp_path: Path, redirect: str) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        registered = await _register(client, redirect)
        start = await _authorize(client, registered["client_id"], redirect)
        assert start.status_code == 302, start.text
        github_state = _query(start.headers["location"])["state"]
        return await client.get(
            GITHUB_CALLBACK_PATH, params={"code": "gh-code", "state": github_state}
        )

    callback = _run(_app(tmp_path), body)
    assert _code_from(callback, redirect)
    query = parse_qs(urlsplit(callback.headers["location"]).query)
    assert query["iss"] == [_issuer(tmp_path)]
    assert query["state"] == [CLIENT_STATE]


# ---------------------------------------------------------------- REQ-ISS-3


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ({"resource": "https://elsewhere.example"}, "invalid_target"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": "too-short"}, "invalid_request"),
        ({"scope": "admin"}, "invalid_scope"),
    ],
    ids=["provider-refusal", "sdk-validation", "malformed-challenge", "scope"],
)
@pytest.mark.parametrize("redirect", [CLAUDE_CALLBACK, CHATGPT_STABLE], ids=["claude", "chatgpt"])
def test_req_iss_3_error_redirects_carry_the_issuer(
    tmp_path: Path, redirect: str, extra: dict[str, str], error: str
) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        registered = await _register(client, redirect)
        return await _authorize(client, registered["client_id"], redirect, **extra)

    response = _run(_app(tmp_path), body)
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(f"{redirect}?")
    query = parse_qs(urlsplit(location).query)
    assert query["error"] == [error]
    assert query["state"] == [CLIENT_STATE]
    assert query["iss"] == [_issuer(tmp_path)]
    assert "code" not in query


def test_req_iss_3_iss_is_added_without_changing_the_other_parameters(tmp_path: Path) -> None:
    async def body(client: httpx2.AsyncClient) -> httpx2.Response:
        registered = await _register(client)
        return await client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": registered["client_id"],
                "redirect_uri": CLAUDE_CALLBACK,
                "state": "",
            },
        )

    response = _run(_app(tmp_path), body)
    assert response.status_code == 302, response.text
    pairs = parse_qsl(urlsplit(response.headers["location"]).query, keep_blank_values=True)
    assert pairs[-1] == ("iss", _issuer(tmp_path))
    assert ("state", "") in pairs
    assert [name for name, _ in pairs].count("iss") == 1
    assert dict(pairs)["error"] == "invalid_request"


def test_req_iss_3_the_github_redirect_and_refusals_get_no_issuer(tmp_path: Path) -> None:
    async def body(client: httpx2.AsyncClient) -> tuple[httpx2.Response, httpx2.Response]:
        registered = await _register(client)
        start = await _authorize(client, registered["client_id"])
        unknown = await _authorize(client, "made-up-client")
        return start, unknown

    start, unknown = _run(_app(tmp_path), body)
    assert start.status_code == 302
    assert start.headers["location"].startswith("https://github.com/login/oauth/authorize?")
    assert "iss" not in _query(start.headers["location"])
    assert unknown.status_code == 400
    assert "location" not in unknown.headers
