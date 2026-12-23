"""The hosted server's daily cron: drop the past days' per-user call counts (BUI-2775).

``lifescape.store_db.DatabaseStore.count_call`` keeps each user's tool calls for the current UTC
day in ``daily_tool_calls`` and drops the past days' rows, but only when a call comes. With no
traffic, the last active day's rows, which name the users who called, would stay with no end
date. Vercel calls ``GET /api/cron/daily-calls`` (``CRON_PATH``) once a day (``vercel.json``
``crons``, always UTC), and the route deletes every row of a day before today.

Vercel sends ``Authorization: Bearer <CRON_SECRET>`` when the project sets ``CRON_SECRET``; any
other request, and every request while ``CRON_SECRET`` is unset, answers 401 and deletes
nothing. When the store cannot be written, it answers 503 and logs the store's message.
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable
from datetime import date
from typing import Protocol

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from lifescape.store import StoreError
from lifescape.usage import bearer_token

CRON_PATH = "/api/cron/daily-calls"
CRON_SECRET_ENV = "CRON_SECRET"
LOGGER = logging.getLogger(__name__)


class PastCalls(Protocol):
    """Per-user call counts per UTC day whose past days can be dropped."""

    def drop_past_calls(self, day: str) -> int:
        """Delete every count of a day before ``day`` and return how many rows went."""
        ...


def daily_calls_route(calls: PastCalls, cron_secret: str, today: Callable[[], date]) -> Route:
    """``GET /api/cron/daily-calls``: drop the counts of every UTC day before ``today()``.

    ``cron_secret`` is ``CRON_SECRET``; blank, no request is let in."""
    expected = cron_secret.strip().encode()

    # A plain function: Starlette runs it in a worker thread, so the delete never blocks the
    # event loop.
    def drop_past_calls(request: Request) -> Response:
        given = bearer_token(request).encode()
        if not expected or not hmac.compare_digest(given, expected):
            return JSONResponse(
                {
                    "error": "unauthorized",
                    "detail": f"send Authorization: Bearer {CRON_SECRET_ENV}",
                },
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        before = today().isoformat()
        try:
            deleted = calls.drop_past_calls(before)
        except StoreError as exc:
            # The store's message can name its host: it goes to the log, not the answer.
            LOGGER.error("GET %s cannot drop the past days' call counts: %s", CRON_PATH, exc)
            return JSONResponse(
                {
                    "error": "store_unavailable",
                    "detail": "the past call counts cannot be dropped now; see the server log",
                },
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        LOGGER.info("GET %s dropped %d call-count rows before %s", CRON_PATH, deleted, before)
        return JSONResponse(
            {"before": before, "deleted": deleted}, headers={"Cache-Control": "no-store"}
        )

    return Route(CRON_PATH, drop_past_calls, methods=["GET"])
