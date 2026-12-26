"""BUI-2337: every hosted /api/mcp request ends well before the 30 s Vercel function timeout.

Production requests ran to "Task timed out after 30 seconds" about 33 s apart: a signed-in
client's GET opened a standalone SSE stream the stateless server never closes, and a
``fetch_live_evidence`` call chains Census/NOAA requests (10 s socket timeout each) with no
overall limit. These tests start the hosted app cold (a fresh lifespan per test) and drive it in
process; outbound calls are stubs, so no test reaches a network.

- REQ-1: an authed request of any kind gets its answer in under 10 s.
- REQ-2: an outbound call that does not answer in time gives a JSON-RPC error naming the call.
- REQ-3: every /api/mcp answer is logged with its JSON-RPC method, status and duration.

The BUI-2337 card named ``tests/test_mcp_http.py`` for these tests; this file holds them instead
(BUI-2814). ``tests/test_mcp_http.py`` tests the OAuth and tool-set contract of the bare MCP
app on a test origin. These tests need the public site with the hosted MCP mounted at
``HOSTED_ORIGIN``, a cold lifespan per test and stubbed outbound connectors, so they keep their
own fixtures here.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from mcp.server.auth.provider import AccessToken
from mcp_types import METHOD_NOT_FOUND, REQUEST_TIMEOUT
from starlette.applications import Starlette
from starlette.types import Message, Scope

from lifescape import mcp_http, mcp_server
from lifescape.connectors.base import DataRequest, RawResponse
from lifescape.connectors.census_acs import CensusAcsConnector
from lifescape.mcp_http import (
    HOSTED_ORIGIN,
    MAX_NAMED_BODY_BYTES,
    REQUEST_BUDGET_SECONDS,
    _hosted_store,
    create_http_app,
)
from lifescape.mcp_server import OUTBOUND_TIMEOUT_SECONDS, CallLimit, _OutboundDeadline
from lifescape.store import DATABASE_URL_ENV, STORE_ENV
from lifescape.web import create_app

# The card's limit for one hosted request, from arrival to the last byte of its answer.
BUDGET_SECONDS = 10.0
SIGNED_IN = "signed-in-bearer"
EXPIRED = "expired-bearer"
NEW_BERN, LAKE_GENEVA, ASHEVILLE, BOULDER = "3746340", "5541450", "3702140", "0807850"
CENSUS_METRIC = "education_attainment"
VERSION = {"mcp-protocol-version": "2025-06-18"}
JSON_HEADERS = {"Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def _call(tool: str, arguments: dict[str, Any], request_id: int = 7) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }


class Verifier:
    """Knows one live and one expired token for the hosted origin."""

    async def verify_token(self, token: str) -> AccessToken | None:
        if token == SIGNED_IN:
            return AccessToken(
                token=token, client_id="claude", scopes=[], resource=HOSTED_ORIGIN, subject="u1"
            )
        if token == EXPIRED:
            return AccessToken(
                token=token,
                client_id="claude",
                scopes=[],
                resource=HOSTED_ORIGIN,
                subject="u1",
                expires_at=int(time.time()) - 60,
            )
        return None


def _owner_app(tmp_path: Path, **options: Any) -> Starlette:
    return create_http_app(
        output_dir=tmp_path / "mcp",
        base_url=HOSTED_ORIGIN,
        issuer_url=HOSTED_ORIGIN,
        token_verifier=Verifier(),
        **options,
    )


@asynccontextmanager
async def _cold_site(
    tmp_path: Path, token: str | None = SIGNED_IN, **options: Any
) -> AsyncIterator[httpx2.AsyncClient]:
    """The public site with the hosted MCP inside it, its lifespan entered now (a cold start)."""
    site = create_app(tmp_path, hosted_demo=True, hosted_mcp=_owner_app(tmp_path, **options))
    headers = {**JSON_HEADERS, **({"Authorization": f"Bearer {token}"} if token else {})}
    async with (
        site.router.lifespan_context(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site), base_url=HOSTED_ORIGIN, headers=headers
        ) as client,
    ):
        yield client


async def _timed(
    request: Awaitable[httpx2.Response], budget: float = BUDGET_SECONDS
) -> tuple[httpx2.Response, float]:
    started = time.perf_counter()
    with anyio.fail_after(budget):
        response = await request
    return response, time.perf_counter() - started


def _run[T](body: Callable[[], Awaitable[T]]) -> T:
    return anyio.run(body)


async def _warm(client: httpx2.AsyncClient) -> None:
    """Load the place catalog with one untimed call, so a timed outbound test measures the
    outbound path only; the cold start has its own budget test (req 1)."""
    response = await client.post(
        "/api/mcp", json=_call("find_place", {"query": "New Bern"}, request_id=1), headers=VERSION
    )
    assert "result" in response.json(), response.text


def test_bui_2337_req_1_cold_start_answers_each_request_under_budget(tmp_path: Path) -> None:
    async def main() -> list[tuple[str, httpx2.Response, float]]:
        async with _cold_site(tmp_path) as client:
            answers = []
            for label, method, body in (
                ("initialize", "POST", INITIALIZE),
                ("initialized", "POST", {"jsonrpc": "2.0", "method": "notifications/initialized"}),
                ("tools/list", "POST", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                ("tools/call", "POST", _call("find_place", {"query": "New Bern"})),
                ("stream", "GET", None),
                ("delete", "DELETE", None),
            ):
                response, seconds = await _timed(
                    client.request(method, "/api/mcp", json=body, headers=VERSION)
                )
                answers.append((label, response, seconds))
            return answers

    answers = {label: (response, seconds) for label, response, seconds in _run(main)}

    assert all(seconds < BUDGET_SECONDS for _, seconds in answers.values())
    assert answers["initialize"][0].json()["result"]["serverInfo"]["name"]
    assert answers["initialized"][0].status_code == 202
    assert answers["tools/list"][0].json()["result"]["tools"]
    assert "New Bern" in answers["tools/call"][0].text
    stream = answers["stream"][0]
    assert stream.status_code == 405
    assert stream.headers["allow"] == "POST"
    assert "POST" in stream.json()["error"]["message"]
    assert answers["delete"][0].status_code == 405


@pytest.mark.parametrize(("token", "status"), [(None, 401), (EXPIRED, 401), (SIGNED_IN, 405)])
def test_bui_2337_req_1_a_stream_request_is_answered_at_once_after_the_auth_check(
    tmp_path: Path, token: str | None, status: int
) -> None:
    """A refused stream still gets the OAuth challenge first: 405 only for a valid token."""

    async def main() -> httpx2.Response:
        async with _cold_site(tmp_path, token=token) as client:
            response, _ = await _timed(client.get("/api/mcp", headers=VERSION))
            return response

    assert _run(main).status_code == status


class StuckLedger:
    """A call ledger whose store never answers until the test lets it go."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def count_call(self, user: str, day: str) -> int:
        del user, day
        self.release.wait(BUDGET_SECONDS)
        return 1


def test_bui_2337_req_1_a_stuck_request_answers_a_named_error_under_budget(
    tmp_path: Path,
) -> None:
    ledger = StuckLedger()

    async def main() -> tuple[httpx2.Response, float]:
        async with _cold_site(
            tmp_path,
            call_limit=CallLimit(ledger=ledger),
            request_budget_seconds=0.5,
        ) as client:
            try:
                return await _timed(
                    client.post(
                        "/api/mcp", json=_call("find_place", {"query": "x"}), headers=VERSION
                    ),
                    budget=3.0,
                )
            finally:
                ledger.release.set()

    response, seconds = _run(main)

    assert seconds < 3.0
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == 7
    assert body["error"]["code"] == REQUEST_TIMEOUT
    assert "tools/call find_place" in body["error"]["message"]
    assert body["error"]["data"] == {"method": "tools/call", "tool": "find_place"}


@pytest.fixture
def census(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[], RawResponse]], None]:
    """Replace the Census ACS request (the outbound call) with ``answer``."""

    def install(answer: Callable[[], RawResponse]) -> None:
        def fetch(self: CensusAcsConnector, request: DataRequest) -> RawResponse:
            del self, request
            return answer()

        monkeypatch.setattr(CensusAcsConnector, "fetch", fetch)

    return install


def _fetch_census(
    tmp_path: Path, places: list[str], *, outbound: float, budget: float
) -> tuple[httpx2.Response, float]:
    async def main() -> tuple[httpx2.Response, float]:
        async with _cold_site(tmp_path, outbound_timeout_seconds=outbound) as client:
            await _warm(client)
            arguments = {"place_ids": places, "metric_ids": [CENSUS_METRIC]}
            return await _timed(
                client.post(
                    "/api/mcp", json=_call("fetch_live_evidence", arguments), headers=VERSION
                ),
                budget=budget,
            )

    return _run(main)


def test_bui_2337_req_2_a_slow_outbound_call_returns_a_named_error_under_budget(
    tmp_path: Path, census: Callable[[Callable[[], RawResponse]], None]
) -> None:
    release = threading.Event()

    def never_answers() -> RawResponse:
        release.wait(BUDGET_SECONDS)
        raise OSError("released")

    census(never_answers)
    try:
        response, seconds = _fetch_census(tmp_path, [NEW_BERN], outbound=0.3, budget=3.0)
    finally:
        release.set()

    assert seconds < 3.0, response.text
    error = response.json()["error"]
    assert error["code"] == REQUEST_TIMEOUT
    assert error["message"].startswith(
        "Census ACS (census_acs, api.census.gov) did not answer within 0.3 s"
    )
    assert error["data"] == {"call": "census_acs", "timeout_seconds": 0.3}


def test_bui_2337_req_2_outbound_calls_share_one_deadline_per_tool_call(
    tmp_path: Path, census: Callable[[Callable[[], RawResponse]], None]
) -> None:
    """Each call alone fits the limit; four in a row do not, so the tool call stops."""

    def slow() -> RawResponse:
        time.sleep(0.25)
        raise OSError("no data")

    census(slow)
    places = [NEW_BERN, LAKE_GENEVA, ASHEVILLE, BOULDER]
    response, _ = _fetch_census(tmp_path, places, outbound=0.5, budget=BUDGET_SECONDS)

    assert response.json()["error"]["data"]["call"] == "census_acs"


def test_bui_2337_req_2_a_fast_outbound_failure_is_still_reported_per_town(
    tmp_path: Path, census: Callable[[Callable[[], RawResponse]], None]
) -> None:
    """The deadline changes only a call that is too slow; other failures keep their path."""

    def refuses() -> RawResponse:
        raise OSError("census answered 503")

    census(refuses)
    response, _ = _fetch_census(tmp_path, [NEW_BERN], outbound=2.0, budget=BUDGET_SECONDS)

    body = response.json()
    assert "result" in body, body
    result = body["result"]
    assert not result.get("isError")
    errors = result["structuredContent"]["errors"]
    assert errors[NEW_BERN] == ["census_acs: census answered 503"]


def test_bui_2337_req_2_hosted_database_connects_with_a_timeout() -> None:
    def store_label(url: str) -> str:
        store, missing, invalid = _hosted_store({STORE_ENV: "database", DATABASE_URL_ENV: url})
        assert store is not None, (missing, invalid)
        return store.label

    assert "connect_timeout=5" in store_label("postgresql://u@db.example/app?sslmode=require")
    assert "sslmode=require" in store_label("postgresql://u@db.example/app?sslmode=require")
    assert "connect_timeout=5" in store_label("postgres://u@db.example/app")
    assert "connect_timeout=2" in store_label("postgres://u@db.example/app?connect_timeout=2")
    assert "connect_timeout" not in store_label("sqlite://")


def test_bui_2337_req_1_default_limits_end_before_the_budget() -> None:
    assert 0 < OUTBOUND_TIMEOUT_SECONDS < REQUEST_BUDGET_SECONDS < BUDGET_SECONDS


def test_bui_2337_req_3_each_answer_logs_method_status_and_duration(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        async with _cold_site(tmp_path) as client:
            await _timed(client.post("/api/mcp", json=INITIALIZE))
            await _timed(
                client.post(
                    "/api/mcp", json=_call("find_place", {"query": "New Bern"}), headers=VERSION
                )
            )
            await _timed(client.post("/api/mcp", content=b"{not json", headers=VERSION))
            await _timed(client.get("/api/mcp", headers=VERSION))
        async with _cold_site(tmp_path, token=None) as client:
            await _timed(client.post("/api/mcp", json=INITIALIZE))

    with caplog.at_level(logging.INFO, logger="lifescape.mcp_http"):
        _run(main)

    records = [
        record
        for record in caplog.records
        if record.name == "lifescape.mcp_http" and record.getMessage().startswith("mcp request ")
    ]
    expected = [
        ("POST", "initialize", None, 200),
        ("POST", "tools/call", "find_place", 200),
        ("POST", "unparsed", None, 400),
        ("GET", "-", None, 405),
        ("POST", "initialize", None, 401),
    ]
    assert len(records) == len(expected), [record.getMessage() for record in records]
    for record, (http, method, tool, status) in zip(records, expected, strict=True):
        line = record.getMessage()
        assert line.startswith(
            f"mcp request method={method} tool={tool or '-'} status={status} duration_ms="
        ), line
        assert line.endswith(f" http={http}"), line
        assert record.__dict__["mcp_method"] == method
        assert record.__dict__["mcp_tool"] == tool
        assert record.__dict__["mcp_status"] == status
        assert isinstance(record.__dict__["duration_ms"], int)
        assert 0 <= record.__dict__["duration_ms"] < BUDGET_SECONDS * 1000


def test_bui_2337_req_3_an_oversized_body_is_logged_and_still_served(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A body past the naming cap is handed on whole; the log says it was not read."""
    padded = {**INITIALIZE, "params": {**INITIALIZE["params"], "pad": "x" * MAX_NAMED_BODY_BYTES}}

    async def main() -> httpx2.Response:
        async with _cold_site(tmp_path) as client:
            response, _ = await _timed(client.post("/api/mcp", json=padded))
            return response

    with caplog.at_level(logging.INFO, logger="lifescape.mcp_http"):
        response = _run(main)

    assert response.json()["result"]["serverInfo"]["name"]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("mcp request ")]
    assert lines and lines[-1].startswith("mcp request method=oversized tool=- status=200 ")


class SlowSource:
    """Stands in for census_acs (the town's only mapped source); its request never answers
    until the test lets it go."""

    name = "census_acs"
    supported_metric_ids = (CENSUS_METRIC,)

    def __init__(self, release: threading.Event) -> None:
        self.release = release

    def fetch(self, request: DataRequest) -> RawResponse:
        del request
        self.release.wait(BUDGET_SECONDS)
        raise OSError("released")

    def normalize(self, response: RawResponse) -> list[Any]:
        raise AssertionError("never reached")

    def validate(self, observations: list[Any]) -> Any:
        raise AssertionError("never reached")


def _slow_source_call(app: Starlette) -> tuple[httpx2.Response, float]:
    async def main() -> tuple[httpx2.Response, float]:
        headers = {**JSON_HEADERS, "Authorization": f"Bearer {SIGNED_IN}"}
        arguments = {"place_ids": [NEW_BERN], "metric_ids": [CENSUS_METRIC]}
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=HOSTED_ORIGIN, headers=headers
            ) as client,
        ):
            await _warm(client)
            return await _timed(
                client.post(
                    "/api/mcp", json=_call("fetch_live_evidence", arguments), headers=VERSION
                ),
                budget=3.0,
            )

    return _run(main)


def test_bui_2337_req_2_injected_connectors_get_the_hosted_deadline(tmp_path: Path) -> None:
    release = threading.Event()
    app = _owner_app(
        tmp_path, outbound_timeout_seconds=0.3, live_connectors=lambda: (SlowSource(release),)
    )
    try:
        response, seconds = _slow_source_call(app)
    finally:
        release.set()

    assert seconds < 3.0
    assert response.json()["error"]["data"] == {"call": "census_acs", "timeout_seconds": 0.3}


def test_bui_2337_req_2_module_defaults_are_read_when_each_call_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default connectors and limits are looked up per call, not frozen at import."""
    release = threading.Event()
    monkeypatch.setattr(mcp_server, "_default_connectors", lambda: (SlowSource(release),))
    monkeypatch.setattr(mcp_server, "OUTBOUND_TIMEOUT_SECONDS", 0.2)
    try:
        response, seconds = _slow_source_call(_owner_app(tmp_path))
    finally:
        release.set()

    assert seconds < 3.0
    assert response.json()["error"]["data"] == {"call": "census_acs", "timeout_seconds": 0.2}


def test_bui_2337_req_1_the_request_budget_default_is_read_at_each_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = StuckLedger()
    monkeypatch.setattr(mcp_http, "REQUEST_BUDGET_SECONDS", 0.3)

    async def main() -> tuple[httpx2.Response, float]:
        async with _cold_site(tmp_path, call_limit=CallLimit(ledger=ledger)) as client:
            try:
                return await _timed(
                    client.post(
                        "/api/mcp", json=_call("find_place", {"query": "x"}), headers=VERSION
                    ),
                    budget=3.0,
                )
            finally:
                ledger.release.set()

    response, seconds = _run(main)

    assert seconds < 3.0
    assert response.json()["error"]["code"] == REQUEST_TIMEOUT


def test_bui_2337_req_2_the_outbound_deadline_starts_at_the_first_outbound_call() -> None:
    """Local work before the first outbound call (a cold catalog load) does not use up the
    APIs' time: on a slow cold start the deadline had expired before Census was asked."""
    deadline = _OutboundDeadline(0.2)
    time.sleep(0.3)

    assert deadline.call("census_acs", lambda: "answered") == "answered"


# BUI-2363: claude.ai opens subscriptions/listen 4-5 times a session. The stateless server sends
# no notifications, so the listen stream carried nothing until the BUI-2337 budget cut it at 8 s
# and left the ASGI response unfinished ("ASGI callable returned without completing response").
LISTEN_SECONDS = 1.0
MODERN_VERSION = "2026-07-28"
LISTEN_HEADERS = {"mcp-protocol-version": MODERN_VERSION, "mcp-method": "subscriptions/listen"}
LISTEN = {
    "jsonrpc": "2.0",
    "id": 9,
    "method": "subscriptions/listen",
    "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "claude-ai", "version": "1"},
        },
        "notifications": {"toolsListChanged": True},
    },
}


def test_bui_2363_req_1_listen_answers_a_complete_json_rpc_error_under_1_s(
    tmp_path: Path,
) -> None:
    async def main() -> tuple[httpx2.Response, float]:
        async with _cold_site(tmp_path) as client:
            return await _timed(client.post("/api/mcp", json=LISTEN, headers=LISTEN_HEADERS))

    response, seconds = _run(main)

    assert seconds < LISTEN_SECONDS, seconds
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    answer = response.json()
    assert answer["jsonrpc"] == "2.0"
    assert answer["id"] == 9
    assert answer["error"]["code"] == METHOD_NOT_FOUND
    assert "subscriptions/listen" in answer["error"]["message"]
    assert "result" not in answer


async def _asgi_exchange(
    tmp_path: Path, body: bytes, headers: dict[str, str]
) -> tuple[list[Message], float]:
    """Send one POST to /api/mcp straight through ASGI and keep every message the app sends."""
    site = create_app(tmp_path, hosted_demo=True, hosted_mcp=_owner_app(tmp_path))
    raw_headers = [
        (b"host", HOSTED_ORIGIN.removeprefix("https://").encode()),
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        *((name.lower().encode(), value.encode()) for name, value in headers.items()),
    ]
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/mcp",
        "raw_path": b"/api/mcp",
        "root_path": "",
        "query_string": b"",
        "headers": raw_headers,
        "server": ("lifescape.buildproven.ai", 443),
        "client": ("127.0.0.1", 50000),
    }
    disconnected = anyio.Event()
    sent: list[Message] = []
    request_sent = False

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    async with site.router.lifespan_context(site):
        started = time.perf_counter()
        with anyio.fail_after(BUDGET_SECONDS):
            await site(scope, receive, send)
        seconds = time.perf_counter() - started
        disconnected.set()
    return sent, seconds


@pytest.mark.parametrize(
    ("token", "status"),
    [(SIGNED_IN, 404), (None, 401), (EXPIRED, 401)],
)
def test_bui_2363_req_2_the_listen_response_completes_and_opens_no_stream(
    tmp_path: Path, token: str | None, status: int
) -> None:
    """The body ends (``more_body`` false) and no SSE stream starts; the OAuth check still
    comes first, so only a valid token reaches the refusal."""
    headers = {**JSON_HEADERS, **LISTEN_HEADERS}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    sent, seconds = _run(lambda: _asgi_exchange(tmp_path, json.dumps(LISTEN).encode(), headers))

    starts = [message for message in sent if message["type"] == "http.response.start"]
    assert len(starts) == 1, sent
    content_type = dict(starts[0]["headers"]).get(b"content-type", b"")
    assert not content_type.startswith(b"text/event-stream"), content_type
    assert sent[-1]["type"] == "http.response.body", sent
    assert sent[-1].get("more_body", False) is False, sent
    assert starts[0]["status"] == status
    assert seconds < LISTEN_SECONDS, seconds


def test_bui_2363_req_2_a_listen_without_an_id_completes_and_opens_no_stream(
    tmp_path: Path,
) -> None:
    """A listen message with no id is a notification, not a request: the transport acknowledges
    it at once, and no stream opens."""
    notification = {key: value for key, value in LISTEN.items() if key != "id"}
    headers = {**JSON_HEADERS, **LISTEN_HEADERS, "Authorization": f"Bearer {SIGNED_IN}"}

    sent, seconds = _run(
        lambda: _asgi_exchange(tmp_path, json.dumps(notification).encode(), headers)
    )

    starts = [message for message in sent if message["type"] == "http.response.start"]
    assert len(starts) == 1, sent
    assert starts[0]["status"] == 202
    assert sent[-1]["type"] == "http.response.body", sent
    assert sent[-1].get("more_body", False) is False, sent
    assert seconds < LISTEN_SECONDS, seconds
