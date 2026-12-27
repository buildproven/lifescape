"""BUI-2815: a JSON-RPC notification that goes past the request budget gets 202 and no body.

- REQ-1: when a notification (a message with a method and no ``id``) has no answer when the
  budget ends, ``HostedRequestGuard`` answers HTTP 202 Accepted with an empty body, as the
  Streamable HTTP transport answers a notification. A request (with an ``id``, also
  ``"id": null``) still gets the named JSON-RPC timeout error.

These tests drive the guard directly around an app that never answers, so the budget always ends
first.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
import pytest
from mcp_types import REQUEST_TIMEOUT
from starlette.types import Message, Receive, Scope, Send

from lifescape.mcp_http import HostedRequestGuard

BUDGET_SECONDS = 0.1


async def _never_answers(scope: Scope, receive: Receive, send: Send) -> None:
    del scope, receive, send
    await anyio.sleep_forever()


def _exchange(message: dict[str, Any]) -> list[Message]:
    body = json.dumps(message).encode()
    scope: Scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/mcp",
        "headers": [(b"content-type", b"application/json")],
    }
    sent: list[Message] = []
    delivered = False

    async def receive() -> Message:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        await anyio.sleep_forever()
        raise AssertionError("unreachable")

    async def send(message: Message) -> None:
        sent.append(message)

    async def main() -> None:
        with anyio.fail_after(3.0):
            await HostedRequestGuard(_never_answers, BUDGET_SECONDS)(scope, receive, send)

    anyio.run(main)
    return sent


def _status_and_body(sent: list[Message]) -> tuple[int, bytes]:
    starts = [message for message in sent if message["type"] == "http.response.start"]
    assert len(starts) == 1, sent
    assert sent[-1]["type"] == "http.response.body", sent
    assert sent[-1].get("more_body", False) is False, sent
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return int(starts[0]["status"]), body


def test_bui_2815_req_1_an_overdue_notification_gets_202_and_no_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}

    with caplog.at_level(logging.INFO, logger="lifescape.mcp_http"):
        status, body = _status_and_body(_exchange(notification))

    assert status == 202
    assert body == b""
    statuses = [getattr(record, "mcp_status", None) for record in caplog.records]
    assert 202 in statuses, statuses


def test_bui_2815_req_1_an_overdue_tool_call_notification_gets_202_and_no_body() -> None:
    notification = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "params": {"name": "find_place", "arguments": {"query": "x"}},
    }

    status, body = _status_and_body(_exchange(notification))

    assert status == 202
    assert body == b""


@pytest.mark.parametrize("request_id", [7, "abc", None])
def test_bui_2815_req_1_an_overdue_request_still_gets_the_named_error(
    request_id: int | str | None,
) -> None:
    request = {"jsonrpc": "2.0", "id": request_id, "method": "tools/list"}

    status, body = _status_and_body(_exchange(request))

    assert status == 200
    answer = json.loads(body)
    assert answer["id"] == request_id
    assert answer["error"]["code"] == REQUEST_TIMEOUT
    assert answer["error"]["data"] == {"method": "tools/list"}


def test_bui_2815_req_1_an_overdue_unparsed_body_still_gets_the_named_error() -> None:
    status, body = _status_and_body(_exchange({"jsonrpc": "2.0", "params": {}}))

    assert status == 200
    answer = json.loads(body)
    assert answer["id"] is None
    assert answer["error"]["data"] == {"method": "unparsed"}
