"""Daily tool-call counts of the hosted MCP server, with no user data (BUI-2376).

Each finished hosted tool call adds 1 to a counter keyed by UTC day (``YYYY-MM-DD``), tool name
and outcome (``ok`` or ``error``). The counter holds nothing else: no user ID, arguments or
results. ``lifescape.store_db.DatabaseStore`` keeps it in the hosted database, so every replica
adds to one count; ``MemoryUsage`` keeps it in one process.

``GET /api/usage`` (``usage_route``) returns the last ``USAGE_DAYS`` days of counts as JSON to a
request with ``Authorization: Bearer <USAGE_TOKEN>``; any other request, and every request while
``USAGE_TOKEN`` is unset, answers 401. When the store cannot be read, it answers 503.

Counting never fails a tool call: ``record_tool_call`` logs the first failure in this process
(``FAILURE_LOG``) and lets the call's own result stand.
"""

from __future__ import annotations

import hmac
import logging
import threading
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Protocol

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from lifescape.store import StoreError

USAGE_PATH = "/api/usage"
USAGE_TOKEN_ENV = "USAGE_TOKEN"
# The days /api/usage returns, today (UTC) included.
USAGE_DAYS = 30
USAGE_TABLE = "tool_call_counts"
# The longest a tool result waits for its count to be written; past it the count is dropped and
# logged (``FAILURE_LOG``), so a stalled database lock or pool checkout never holds a result.
COUNT_TIMEOUT_SECONDS = 1.0
OK = "ok"
ERROR = "error"
OUTCOMES = (OK, ERROR)
LOGGER = logging.getLogger(__name__)

# One counter row: (day, tool, outcome, calls).
UsageRow = tuple[str, str, str, int]
# day -> tool -> outcome -> calls; each tool names both outcomes.
UsageCounts = dict[str, dict[str, dict[str, int]]]


class UsageLedger(Protocol):
    """Counts tool calls per UTC day, tool and outcome."""

    def count_tool_call(self, day: str, tool: str, outcome: str) -> None:
        """Add 1 to the count of ``tool`` calls with ``outcome`` on ``day``."""
        ...

    def tool_usage(self, since: str, until: str) -> list[UsageRow]:
        """Every count from ``since`` to ``until`` (both included), in key order."""
        ...


class MemoryUsage:
    """Tool-call counts in this process only (a server with no database store)."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, str, str], int] = {}
        self._lock = threading.Lock()

    def count_tool_call(self, day: str, tool: str, outcome: str) -> None:
        with self._lock:
            key = (day, tool, outcome)
            self._counts[key] = self._counts.get(key, 0) + 1

    def tool_usage(self, since: str, until: str) -> list[UsageRow]:
        with self._lock:
            return sorted(
                (day, tool, outcome, calls)
                for (day, tool, outcome), calls in self._counts.items()
                if since <= day <= until
            )


class FailureLog:
    """Logs the first counting failure only, so a store that is down does not flood the log."""

    def __init__(self) -> None:
        self._reported = False
        self._lock = threading.Lock()

    def report(self, exc: Exception) -> None:
        with self._lock:
            if self._reported:
                return
            self._reported = True
        LOGGER.error(
            "tool-call counting failed; the tool calls still answer, and later counting "
            "failures in this process are not logged: %s: %s",
            type(exc).__name__,
            exc,
        )


FAILURE_LOG = FailureLog()


def record_tool_call(ledger: UsageLedger, day: str, tool: str, outcome: str) -> None:
    """Count one finished call of ``tool``. A failure to count is logged once per process and
    never raised: the count is a side signal, and the tool call's own result must stand."""
    if outcome not in OUTCOMES:
        raise ValueError(f"tool-call outcome must be one of {', '.join(OUTCOMES)}: {outcome!r}")
    try:
        ledger.count_tool_call(day, tool, outcome)
    except Exception as exc:
        # Any failure (the store's StoreError, a pool timeout, a driver fault) leaves the call's
        # own result; the first one is logged with its type and message.
        FAILURE_LOG.report(exc)


def usage_counts(rows: Iterable[UsageRow]) -> UsageCounts:
    """Nest counter rows by day, then tool; each tool gets both outcomes (0 when none)."""
    counts: UsageCounts = {}
    for day, tool, outcome, calls in rows:
        outcomes = counts.setdefault(day, {}).setdefault(tool, dict.fromkeys(OUTCOMES, 0))
        outcomes[outcome] = outcomes.get(outcome, 0) + calls
    return counts


def bearer_token(request: Request) -> str:
    """The value of ``Authorization: Bearer <value>``, or empty for any other header."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def usage_route(ledger: UsageLedger, admin_token: str, today: Callable[[], date]) -> Route:
    """``GET /api/usage``: the last ``USAGE_DAYS`` days of counts for the owner's admin token.

    ``admin_token`` is ``USAGE_TOKEN``; blank, no request is let in."""
    expected = admin_token.strip().encode()

    # A plain function: Starlette runs it in a worker thread, so the store query never blocks
    # the event loop.
    def tool_usage(request: Request) -> Response:
        given = bearer_token(request).encode()
        if not expected or not hmac.compare_digest(given, expected):
            return JSONResponse(
                {
                    "error": "unauthorized",
                    "detail": f"send Authorization: Bearer {USAGE_TOKEN_ENV}",
                },
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        until = today()
        since = until - timedelta(days=USAGE_DAYS - 1)
        try:
            rows = ledger.tool_usage(since.isoformat(), until.isoformat())
        except StoreError as exc:
            # The store's message can name its host: it goes to the log, not the answer.
            LOGGER.error("GET %s cannot read the tool-call counts: %s", USAGE_PATH, exc)
            return JSONResponse(
                {
                    "error": "store_unavailable",
                    "detail": "the tool-call counts cannot be read now; see the server log",
                },
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        body = {"from": since.isoformat(), "to": until.isoformat(), "days": usage_counts(rows)}
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    return Route(USAGE_PATH, tool_usage, methods=["GET"])
