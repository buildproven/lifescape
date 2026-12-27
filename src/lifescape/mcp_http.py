"""Hosted Lifescape MCP endpoint: Streamable HTTP behind an OAuth 2.0 resource server.

Agent-first surface (machine-setup ``docs/AGENT-FIRST.md``): chat on web and mobile reaches
Lifescape only over HTTP, so this app serves the same tools as the stdio server
(``lifescape.mcp_server.create_server``) at ``/api/mcp``, the path the fleet tools probe
(machine-setup ``scripts/plugin-connect.sh``, ``scripts/sweep.mjs``). It never issues tokens;
sign-in belongs to the authorization server named by ``issuer_url``.

- A request to ``/api/mcp`` without a valid bearer token gets 401 with
  ``WWW-Authenticate: Bearer resource_metadata="<origin>/.well-known/oauth-protected-resource"``.
- ``/.well-known/oauth-protected-resource`` serves RFC 9728 metadata naming the issuer. The
  resource identifier is the public origin: RFC 9728 §3.1 builds the metadata URL from the
  resource, so a root metadata path names the origin, and the metadata stays self-consistent
  for clients that check §3.3.
- A token counts only when ``token_verifier`` accepts it and reports it was issued for that
  resource (``AccessToken.resource``, the RFC 8707 resource indicator).

``create_owner_http_app`` is the hosted app: the same origin also serves the authorization
server (``lifescape.oauth``) that signs users in through GitHub and issues those tokens: the
owner only, or any GitHub user with ``LIFESCAPE_SIGNUP=open`` (BUI-2212). Each tool call acts for
the token's ``sub`` and counts against that user's ``LIFESCAPE_DAILY_CALLS`` for the UTC day.
Each finished tool call also adds 1 to a count per UTC day, tool and outcome, with no user data;
``GET /api/usage`` returns the last 30 days of those counts to the owner's ``USAGE_TOKEN`` only
(``lifescape.usage``, BUI-2376). Once a day, Vercel's cron calls ``GET /api/cron/daily-calls``
with ``CRON_SECRET``, which drops the past days' per-user call counts (``lifescape.cron``,
BUI-2775).
``create_hosted_mcp_app`` builds it from the deployment's environment for the public site
(``lifescape.web.create_hosted_site``); with a setting missing or unusable, every owner path
answers 503 naming the variables, so the site's pages still serve.

Every ``/api/mcp`` request ends well inside the 30 s function limit (BUI-2337):

- A signed-in GET answers 405 (``Allow: POST``): the server is stateless, so a standalone SSE
  stream would carry nothing and stay open until the platform killed the function.
- A signed-in ``subscriptions/listen`` request answers a JSON-RPC "method not found" error at
  once (BUI-2363): the server sends no notifications, so a listen stream would carry nothing and
  stay open until the budget cut it, leaving the ASGI response unfinished.
- A request answers within ``REQUEST_BUDGET_SECONDS``; past it, a JSON-RPC error names the
  method (and tool). A tool's public-data requests stop sooner, at
  ``lifescape.mcp_server.OUTBOUND_TIMEOUT_SECONDS``, with an error that names the API.
- Each answer is logged:
  ``mcp request method=<JSON-RPC method> tool=<name> status=<code> duration_ms=<n> http=<verb>``.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, urlsplit

import anyio
import httpx2
from mcp.server.auth.middleware.bearer_auth import RequireAuthMiddleware
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.inbound import ERROR_CODE_HTTP_STATUS
from mcp_types import INVALID_REQUEST, METHOD_NOT_FOUND, REQUEST_TIMEOUT
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from lifescape.cron import CRON_PATH, CRON_SECRET_ENV, daily_calls_route
from lifescape.mcp_server import (
    DAILY_CALLS_ENV,
    CallLimit,
    CallLimitConfigError,
    ConnectorFactory,
    create_server,
    daily_calls_from_env,
)
from lifescape.oauth import (
    AUTHORIZE_PATH,
    GITHUB_CALLBACK_PATH,
    METADATA_PATH,
    REGISTER_PATH,
    REQUIRED_ENV,
    SIGNUP_ENV,
    TOKEN_PATH,
    OAuthConfigError,
    OAuthSettings,
    OwnerAuthorizationServer,
)
from lifescape.store import (
    DATABASE_STORE,
    DATABASE_URL_ENV,
    OWNER_LOGIN_ENV,
    STORE_ENV,
    Store,
    StoreConfigError,
    store_from_env,
)
from lifescape.store_db import DatabaseStore
from lifescape.usage import USAGE_PATH, USAGE_TOKEN_ENV, MemoryUsage, UsageLedger, usage_route

MCP_PATH = "/api/mcp"
RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
# The public origin. The GitHub OAuth app's callback is <origin>/oauth/github/callback.
HOSTED_ORIGIN = "https://lifescape.buildproven.ai"
# Every variable the hosted endpoint needs, in the order a 503 names them.
HOSTED_ENV = (*REQUIRED_ENV, STORE_ENV, DATABASE_URL_ENV)
# The paths the owner app serves; the public site hands exactly these to it.
OWNER_PATHS = (
    MCP_PATH,
    RESOURCE_METADATA_PATH,
    METADATA_PATH,
    AUTHORIZE_PATH,
    TOKEN_PATH,
    REGISTER_PATH,
    GITHUB_CALLBACK_PATH,
    USAGE_PATH,
    CRON_PATH,
)
ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
LOGGER = logging.getLogger(__name__)
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
DEFAULT_PORTS = {"http": 80, "https": 443}
# The longest one /api/mcp request runs before it answers a JSON-RPC error (BUI-2337): above
# the outbound limit, so a slow API is named first, and far below the 30 s function limit.
REQUEST_BUDGET_SECONDS = 8.0
# Seconds the hosted database store waits to connect, unless its URL sets connect_timeout.
DATABASE_CONNECT_TIMEOUT_SECONDS = 5
POSTGRES_BACKENDS = frozenset({"postgres", "postgresql"})
# The longest POST body read to name its JSON-RPC method in the log; a longer one passes on
# unread past this point and is logged as ``oversized``.
MAX_NAMED_BODY_BYTES = 1024 * 1024
# A client-sent method or tool name is logged only when it looks like one.
LOGGABLE_NAME = re.compile(r"[A-Za-z0-9_./-]{1,64}")
# The JSON-RPC method whose answer is a notification stream; the stateless server refuses it.
LISTEN_METHOD = "subscriptions/listen"
# The ASGI scope key that carries a request's ``_RpcCall`` from the guard to the stream refusal.
RPC_CALL_SCOPE_KEY = "lifescape.mcp_call"


class HttpConfigError(ValueError):
    """A hosted-endpoint setting cannot serve OAuth safely."""


def _secure_url(value: str, label: str) -> tuple[SplitResult, str]:
    """Parse ``value``: an https URL, or http on a loopback host for local development.

    Returns the parts and the normalized netloc: lowercase host, IPv6 in brackets, and the port
    only when it is not the scheme default.
    """
    parts = urlsplit(value.strip())
    try:
        port = parts.port
    except ValueError as error:
        raise HttpConfigError(f"{label} has an invalid port: {value!r}") from error
    hostname = parts.hostname
    secure = parts.scheme == "https" or (parts.scheme == "http" and hostname in LOOPBACK_HOSTS)
    if not hostname or not secure:
        raise HttpConfigError(
            f"{label} must be an https URL (http only on a loopback host): {value!r}"
        )
    if parts.username is not None or parts.password is not None:
        raise HttpConfigError(f"{label} must not carry credentials: {value!r}")
    if parts.query or parts.fragment:
        raise HttpConfigError(f"{label} must not have a query or fragment: {value!r}")
    host = f"[{hostname}]" if ":" in hostname else hostname
    if port is None or port == DEFAULT_PORTS[parts.scheme]:
        return parts, host
    return parts, f"{host}:{port}"


def public_origin(base_url: str) -> str:
    """The public origin (``scheme://host[:port]``) the endpoint is reached at."""
    parts, netloc = _secure_url(base_url, "base_url")
    if parts.path not in ("", "/"):
        raise HttpConfigError(
            f"base_url must be an origin without a path (the endpoint is <origin>{MCP_PATH}): "
            f"{base_url!r}"
        )
    return f"{parts.scheme}://{netloc}"


def issuer_identifier(issuer_url: str) -> str:
    """The issuer without trailing slashes, so ``https://x/`` and ``https://x`` name one issuer."""
    _secure_url(issuer_url, "issuer_url")
    return issuer_url.strip().rstrip("/")


@dataclass(frozen=True)
class _RpcCall:
    """What one /api/mcp request asks for, as far as its body tells: ``-`` when there is no
    body to read (not a POST), ``unparsed`` when it is not one JSON-RPC message, ``oversized``
    when it is longer than ``MAX_NAMED_BODY_BYTES``. ``notification`` is true for a message with
    a method and no ``id`` member, which the client expects no answer to (BUI-2815)."""

    method: str = "-"
    request_id: str | int | None = None
    tool: str | None = None
    notification: bool = False

    @property
    def label(self) -> str:
        return self.method if self.tool is None else f"{self.method} {self.tool}"


def _loggable(value: object) -> str | None:
    return value if isinstance(value, str) and LOGGABLE_NAME.fullmatch(value) else None


def _rpc_call(body: bytes) -> _RpcCall:
    try:
        message: object = json.loads(body)
    except ValueError:
        return _RpcCall("unparsed")
    if not isinstance(message, dict) or "method" not in message:
        return _RpcCall("unparsed")
    method = _loggable(message["method"]) or "unnamed"
    raw_id = message.get("id")
    request_id = raw_id if isinstance(raw_id, str | int) and not isinstance(raw_id, bool) else None
    params = message.get("params")
    tool = None
    if method == "tools/call" and isinstance(params, dict):
        tool = _loggable(params.get("name")) or "unnamed"
    return _RpcCall(method, request_id, tool, notification="id" not in message)


def _log_answer(http_method: str, call: _RpcCall, status: int | str, duration_ms: int) -> None:
    """One line per /api/mcp answer; the same values ride on the record for log search."""
    LOGGER.info(
        "mcp request method=%s tool=%s status=%s duration_ms=%d http=%s",
        call.method,
        call.tool or "-",
        status,
        duration_ms,
        http_method,
        extra={
            "mcp_method": call.method,
            "mcp_tool": call.tool,
            "mcp_status": status,
            "duration_ms": duration_ms,
            "http_method": http_method,
        },
    )


async def _read_body(receive: Receive, limit: int) -> tuple[bytes, bool]:
    """The body, up to the first chunk past ``limit`` bytes, and whether it is all there."""
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return b"".join(chunks), True
        chunk: bytes = message.get("body", b"")
        chunks.append(chunk)
        size += len(chunk)
        if not message.get("more_body", False):
            return b"".join(chunks), True
        if size > limit:
            return b"".join(chunks), False


def _replay(body: bytes, complete: bool, receive: Receive) -> Receive:
    """A ``receive`` that gives the ``body`` already read once, then reads on from the client
    (the rest of an incomplete body, then its disconnect)."""
    pending = True

    async def replay() -> Message:
        nonlocal pending
        if pending:
            pending = False
            return {"type": "http.request", "body": body, "more_body": not complete}
        return await receive()

    return replay


class HostedRequestGuard:
    """Ends every /api/mcp request within its budget and logs each answer (BUI-2337).

    ``budget_seconds`` unset, ``REQUEST_BUDGET_SECONDS`` is read at each request. Past the
    budget, a request with no answer yet gets a JSON-RPC error (HTTP 200, the request's id) that
    names its method and tool; a notification (no ``id``) gets 202 Accepted with no body, as the
    Streamable HTTP transport answers one (BUI-2815). A POST's body (up to
    ``MAX_NAMED_BODY_BYTES``) is read to name them and then handed on unchanged, so the OAuth
    challenge and the transport see the request as it came.
    """

    def __init__(self, app: ASGIApp, budget_seconds: float | None = None) -> None:
        self.app = app
        self.budget_seconds = budget_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        seconds = REQUEST_BUDGET_SECONDS if self.budget_seconds is None else self.budget_seconds
        started = time.perf_counter()
        call = _RpcCall()
        status: int | None = None
        outcome = "none"

        async def tracked(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            with anyio.move_on_after(seconds) as budget:
                downstream = receive
                if scope["method"] == "POST":
                    body, complete = await _read_body(receive, MAX_NAMED_BODY_BYTES)
                    call = _rpc_call(body) if complete else _RpcCall("oversized")
                    downstream = _replay(body, complete, receive)
                await self.app({**scope, RPC_CALL_SCOPE_KEY: call}, downstream, tracked)
            if budget.cancelled_caught and status is None:
                await self._overdue(call, seconds)(scope, receive, tracked)
        except Exception:
            outcome = "error"
            raise
        finally:
            _log_answer(
                scope["method"],
                call,
                outcome if status is None else status,
                round((time.perf_counter() - started) * 1000),
            )

    @staticmethod
    def _overdue(call: _RpcCall, seconds: float) -> Response:
        if call.notification:
            return Response(status_code=202)
        data: dict[str, Any] = {"method": call.method}
        if call.tool is not None:
            data["tool"] = call.tool
        message = (
            f"{call.label} did not finish within {seconds:g} s, so the server "
            "stopped waiting. Try again; if it keeps happening, ask for less at once."
        )
        error = {"code": REQUEST_TIMEOUT, "message": message, "data": data}
        return JSONResponse({"jsonrpc": "2.0", "id": call.request_id, "error": error})


def _listen_refusal(request_id: str | int) -> Response:
    """The answer to ``subscriptions/listen`` (BUI-2363): "method not found", with the HTTP
    status the Streamable HTTP transport gives that code, as the MCP SDK answers a server that
    does not serve the method. It is one complete JSON body, so no stream opens."""
    error = {
        "code": METHOD_NOT_FOUND,
        "message": (
            f"Method not found: {LISTEN_METHOD}. This server is stateless and sends no "
            "notifications, so there is nothing to listen for"
        ),
    }
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "error": error},
        status_code=ERROR_CODE_HTTP_STATUS[METHOD_NOT_FOUND],
    )


def _no_streams(app: ASGIApp) -> ASGIApp:
    """``app`` with the requests that open a stream refused at once: a stateless server has
    nothing to send on one, so it would only stay open until the budget cut it.

    - GET (a standalone SSE stream, BUI-2337) answers 405: the Streamable HTTP transport lets a
      server refuse it.
    - A ``subscriptions/listen`` request (BUI-2363) answers ``_listen_refusal``. Its method and
      id come from the ``_RpcCall`` that ``HostedRequestGuard`` put in the scope; one without an
      id is not a request, so the transport answers it.
    """

    async def refuse_streams(scope: Scope, receive: Receive, send: Send) -> None:
        call = scope.get(RPC_CALL_SCOPE_KEY)
        if (
            isinstance(call, _RpcCall)
            and call.method == LISTEN_METHOD
            and call.request_id is not None
        ):
            await _listen_refusal(call.request_id)(scope, receive, send)
            return
        if scope["type"] == "http" and scope["method"] == "GET":
            error = {
                "code": INVALID_REQUEST,
                "message": (
                    "Method Not Allowed: this server is stateless and opens no standalone "
                    "SSE stream; send each JSON-RPC message by POST"
                ),
            }
            response = JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": error},
                status_code=405,
                headers={"Allow": "POST"},
            )
            await response(scope, receive, send)
            return
        await app(scope, receive, send)

    return refuse_streams


def _guard_mcp_route(app: Starlette, budget_seconds: float | None) -> None:
    """Refuse a signed-in stream request after the auth check, and hold every request to the
    budget."""
    routes = [item for item in app.routes if isinstance(item, Route) and item.path == MCP_PATH]
    require_auth = routes[0].app if len(routes) == 1 else None
    if not isinstance(require_auth, RequireAuthMiddleware):
        raise TypeError(f"{MCP_PATH} is not one route behind the bearer-token check")
    route = routes[0]
    require_auth.app = _no_streams(require_auth.app)
    route.app = HostedRequestGuard(require_auth, budget_seconds)


def create_http_app(
    *,
    output_dir: Path,
    base_url: str,
    issuer_url: str,
    token_verifier: TokenVerifier,
    config_dir: Path | None = None,
    store: Store | None = None,
    call_limit: CallLimit | None = None,
    request_budget_seconds: float | None = None,
    outbound_timeout_seconds: float | None = None,
    live_connectors: ConnectorFactory | None = None,
    usage: UsageLedger | None = None,
) -> Starlette:
    """Build the ASGI app for the hosted endpoint at ``<base_url>/api/mcp``.

    ``store`` keeps research packets and run report indexes; unset, ``LIFESCAPE_STORE`` in the
    process environment picks it (``lifescape.mcp_server.create_server``). ``call_limit`` sets
    each signed-in user's tool calls per UTC day (default ``CallLimit()``).
    ``request_budget_seconds`` (default ``REQUEST_BUDGET_SECONDS``) bounds each request and
    ``outbound_timeout_seconds`` (default ``lifescape.mcp_server.OUTBOUND_TIMEOUT_SECONDS``)
    each tool call's public-data requests (BUI-2337); ``live_connectors`` builds those
    connectors (default: the public-data connectors). ``usage`` counts each finished tool call
    (``lifescape.usage``); unset, a database store counts in its database.

    Run its lifespan (any ASGI server does) before serving requests: it starts the Streamable
    HTTP session manager. Sessions are stateless and answers are JSON, so any replica can serve
    any request.
    """
    origin = public_origin(base_url)
    # Validate through the model: its config keeps a path-less URL free of a trailing slash.
    auth = AuthSettings.model_validate(
        {
            "issuer_url": issuer_identifier(issuer_url),
            "resource_server_url": origin,
            "validate_token_resource": True,
        }
    )
    server = create_server(
        output_dir=output_dir,
        config_dir=config_dir,
        auth=auth,
        token_verifier=token_verifier,
        store=store,
        call_limit=call_limit,
        outbound_timeout_seconds=outbound_timeout_seconds,
        live_connectors=live_connectors,
        usage=usage,
    )
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[urlsplit(origin).netloc],
            allowed_origins=[origin],
        ),
    )
    _guard_mcp_route(app, request_budget_seconds)
    return app


def create_owner_http_app(
    *,
    output_dir: Path,
    base_url: str,
    env: Mapping[str, str],
    config_dir: Path | None = None,
    github_transport: httpx2.AsyncBaseTransport | None = None,
    store: Store | None = None,
    call_limit: CallLimit | None = None,
    live_connectors: ConnectorFactory | None = None,
) -> Starlette:
    """Build the hosted app: the MCP endpoint and its authorization server.

    Reads the OAuth settings from ``env`` first, so a missing variable stops the server at
    start (``OAuthConfigError`` names it), and so does an unusable ``LIFESCAPE_DAILY_CALLS``
    (``CallLimitConfigError``). ``call_limit`` unset, that variable sets the daily limit.
    ``store`` unset, ``LIFESCAPE_STORE`` in ``env`` picks it. A database store also records
    spent codes and refresh tokens, so every replica on that database refuses a grant another
    replica exchanged (BUI-2027); the local store is one process, so they are recorded in it.
    The local store keeps one person's files, so with signup open it is refused
    (``StoreConfigError``, BUI-2673).
    ``github_transport`` replaces the network for tests, and ``live_connectors`` the
    public-data connectors (``create_http_app``). ``GET /api/usage`` serves the tool-call counts
    (in the database store, or in this process for any other store) to ``USAGE_TOKEN`` in ``env``;
    unset, it answers 401 to every request (BUI-2376). With a database store, the daily cron
    ``GET /api/cron/daily-calls`` drops the past days' per-user call counts for ``CRON_SECRET``
    in ``env`` only (``lifescape.cron``, BUI-2775).
    """
    settings = OAuthSettings.from_env(env)
    limit = CallLimit(per_day=daily_calls_from_env(env)) if call_limit is None else call_limit
    origin = public_origin(base_url)
    records = store_from_env(output_dir, env) if store is None else store
    if settings.open_signup and not isinstance(records, DatabaseStore):
        raise StoreConfigError(
            f"{SIGNUP_ENV}=open needs {STORE_ENV}={DATABASE_STORE}: the {records.label} keeps one "
            "person's files, so every user would read the others' records"
        )
    authorization = OwnerAuthorizationServer(
        settings,
        issuer=origin,
        resource=origin,
        grants=records if isinstance(records, DatabaseStore) else None,
        github_transport=github_transport,
    )
    usage: UsageLedger = records if isinstance(records, DatabaseStore) else MemoryUsage()
    app = create_http_app(
        output_dir=output_dir,
        base_url=origin,
        issuer_url=origin,
        token_verifier=authorization,
        config_dir=config_dir,
        store=records,
        call_limit=limit,
        live_connectors=live_connectors,
        usage=usage,
    )
    app.router.routes.extend(authorization.routes())
    app.router.routes.append(usage_route(usage, env.get(USAGE_TOKEN_ENV, ""), limit.today))
    if isinstance(records, DatabaseStore):
        # Another store counts calls in this process, and they go with it.
        app.router.routes.append(
            daily_calls_route(records, env.get(CRON_SECRET_ENV, ""), limit.today)
        )
    return app


def _with_connect_timeout(url: str) -> str:
    """``url`` with ``connect_timeout`` for a Postgres database, unless it sets one, so an
    unreachable database fails in seconds instead of at the function limit (BUI-2337)."""
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        return url  # DatabaseStore.from_url names the problem
    if parsed.get_backend_name() not in POSTGRES_BACKENDS or "connect_timeout" in parsed.query:
        return url
    timeout = {"connect_timeout": str(DATABASE_CONNECT_TIMEOUT_SECONDS)}
    return parsed.update_query_dict(timeout).render_as_string(hide_password=False)


def _hosted_store(env: Mapping[str, str]) -> tuple[Store | None, list[str], list[str]]:
    """The hosted database store, or the store variables that are missing or unusable.

    The hosted server has no disk that outlives a request, so only the database store serves.
    Rows saved before they had an owner go to ``OWNER_GITHUB_LOGIN`` (BUI-2211).
    """
    kind = env.get(STORE_ENV, "").strip()
    url = env.get(DATABASE_URL_ENV, "").strip()
    missing = [name for name, value in ((STORE_ENV, kind), (DATABASE_URL_ENV, url)) if not value]
    invalid = [STORE_ENV] if kind and kind != DATABASE_STORE else []
    if missing or invalid:
        return None, missing, invalid
    try:
        owner = env.get(OWNER_LOGIN_ENV, "").strip() or None
        return DatabaseStore.from_url(_with_connect_timeout(url), owner=owner), [], []
    except StoreConfigError:
        # The message can name the URL's host and user; the 503 names the variable only.
        return None, [], [DATABASE_URL_ENV]


def _unconfigured_app(missing: Sequence[str], invalid: Sequence[str]) -> Starlette:
    """Every owner path answers 503 naming the variables to set or fix (names, never values)."""
    steps = []
    if missing:
        steps.append(f"set {', '.join(missing)}")
    if invalid:
        steps.append(f"fix {', '.join(invalid)}")
    detail = f"The hosted Lifescape MCP is not configured: {'; '.join(steps)}, then redeploy."
    body = {
        "error": "not_configured",
        "detail": detail,
        "missing": list(missing),
        "invalid": list(invalid),
    }
    LOGGER.error(detail)

    async def unavailable(request: Request) -> Response:
        return JSONResponse(body, status_code=503)

    return Starlette(routes=[Route(path, unavailable, methods=ALL_METHODS) for path in OWNER_PATHS])


def create_hosted_mcp_app(
    *,
    output_dir: Path,
    env: Mapping[str, str],
    base_url: str = HOSTED_ORIGIN,
    github_transport: httpx2.AsyncBaseTransport | None = None,
) -> Starlette:
    """The owner app for the public site, read from the deployment's ``env``.

    Every missing or unusable variable is named at once; any of them makes every owner path
    answer 503 instead (``_unconfigured_app``), so the site's pages still serve.
    """
    missing: list[str] = []
    invalid: list[str] = []
    try:
        OAuthSettings.from_env(env)
    except OAuthConfigError as error:
        missing.extend(error.missing)
        invalid.extend(error.invalid)
    try:
        daily_calls_from_env(env)
    except CallLimitConfigError:
        invalid.append(DAILY_CALLS_ENV)
    store, store_missing, store_invalid = _hosted_store(env)
    missing.extend(store_missing)
    invalid.extend(store_invalid)
    if store is None or missing or invalid:
        return _unconfigured_app(missing, invalid)
    return create_owner_http_app(
        output_dir=output_dir,
        base_url=base_url,
        env=env,
        github_transport=github_transport,
        store=store,
    )
