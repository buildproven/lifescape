"""OAuth 2.1 authorization server for the hosted Lifescape MCP endpoint (BUI-1903).

Claude's and ChatGPT's OAuth clients sign users in here; sign-in is delegated to GitHub. With
``LIFESCAPE_SIGNUP`` unset or ``owner``, only the GitHub login in ``OWNER_GITHUB_LOGIN`` gets a
token; with ``open``, any GitHub login does (BUI-2212). Each token's ``sub`` is the user the hosted
store keeps records for: the exact ``OWNER_GITHUB_LOGIN`` value for the owner (BUI-2211 moved the
owner's rows to it), ``github:<numeric account ID>`` for anyone else (BUI-2773: a login its holder
gives up can be claimed by another account, an ID cannot). ``OWNER_GITHUB_ID``, when set, names the
owner by account ID instead of login, so a claimed owner login is only another visitor.
Port of retire-runway BUI-1857.

The MCP SDK handlers serve ``/authorize`` and ``/token`` (they check PKCE S256, the client, the
redirect, and the code's client and expiry). This module adds the server metadata, dynamic
client registration at ``/register``, the GitHub callback, and Client ID Metadata Documents
(CIMD, BUI-2361): a client ID that is an ``https`` URL names a JSON document that lists the
client's redirects. ``/authorize`` fetches it and accepts only a redirect it lists (and that
``/register`` would allow); ``/token`` treats the URL as a public client, proven by the signed
code or refresh token and PKCE, so it does not fetch the document again. MCP 2026-07-28
deprecates dynamic registration for CIMD; ``/register`` stays for the deprecation window.

The server keeps no database, so any replica can serve any request. The client ID, the
sign-in state, the authorization code, the refresh token and the access token are each a JWT
signed with ``LIFESCAPE_OAUTH_SIGNING_KEY`` under its own ``typ`` and ``aud``, so one kind never
passes for another. The one state is the record of spent codes and refresh tokens (a
``GrantLedger``): the hosted app keeps it in the database every replica shares
(``lifescape.store_db.DatabaseStore.claim_grant``, BUI-2027); ``SpentGrants`` keeps it in one
process, for a server that runs as one process.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import ipaddress
import json
import re
import secrets
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple, Protocol
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import jwt
from mcp.server.auth.errors import stringify_pydantic_error
from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.json_response import PydanticJSONResponse
from mcp.server.auth.middleware.client_auth import ClientAuthenticator
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationErrorCode,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import cors_middleware
from mcp.server.transport_security import (
    DEFAULT_MAX_REQUEST_BODY_SIZE,
    RequestBodyLimitMiddleware,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
)
from pydantic import AnyUrl, BaseModel, ValidationError
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from lifescape.store import StoreError

# The names the fleet sets on Vercel (machine-setup ``plugin-connect``), each read under one name.
OWNER_ENV = "OWNER_GITHUB_LOGIN"
GITHUB_CLIENT_ID_ENV = "LIFESCAPE_GITHUB_OAUTH_CLIENT_ID"
GITHUB_CLIENT_SECRET_ENV = "LIFESCAPE_GITHUB_OAUTH_CLIENT_SECRET"
SIGNING_KEY_ENV = "LIFESCAPE_OAUTH_SIGNING_KEY"
REQUIRED_ENV = (OWNER_ENV, GITHUB_CLIENT_ID_ENV, GITHUB_CLIENT_SECRET_ENV, SIGNING_KEY_ENV)
# Optional: the owner's numeric GitHub account ID (``id`` at ``api.github.com/users/<login>``).
OWNER_ID_ENV = "OWNER_GITHUB_ID"
# Optional: who may sign in. Unset or ``owner``, the owner only; ``open``, every GitHub login.
SIGNUP_ENV = "LIFESCAPE_SIGNUP"
SIGNUP_OWNER = "owner"
SIGNUP_OPEN = "open"
MIN_SIGNING_KEY_LENGTH = 32

METADATA_PATH = "/.well-known/oauth-authorization-server"
AUTHORIZE_PATH = "/authorize"
TOKEN_PATH = "/token"
REGISTER_PATH = "/register"
GITHUB_CALLBACK_PATH = "/oauth/github/callback"

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"

CLAUDE_REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"
# ChatGPT apps (OpenAI Apps SDK, developers.openai.com/apps-sdk/build/auth, read 2026-11-23,
# BUI-2207): the stable callback, or one per connector under /connector/oauth/{callback_id}.
CHATGPT_REDIRECT_URI = "https://chatgpt.com/connector_platform_oauth_redirect"
CHATGPT_CALLBACK_PREFIX = "https://chatgpt.com/connector/oauth/"
# The callback ID is one path segment of RFC 3986 unreserved characters, never "." or "..".
CHATGPT_CALLBACK_ID_PATTERN = re.compile(r"(?!\.+\Z)[A-Za-z0-9._~-]{1,128}")
LOOPBACK_REDIRECT_HOSTS = frozenset({"localhost", "127.0.0.1"})
LOOPBACK_REDIRECT_PATH = "/callback"
MAX_REDIRECT_URIS = 5

SCOPE = "mcp"
GRANT_TYPES = ("authorization_code", "refresh_token")
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")
ACCESS_TOKEN_SECONDS = 60 * 60
REFRESH_TOKEN_SECONDS = 30 * 24 * 60 * 60
CODE_SECONDS = 60
STATE_SECONDS = 10 * 60
MAX_CLIENT_STATE = 512
# Claude waits about ten seconds for each endpoint; each GitHub call gets under half of that.
GITHUB_TIMEOUT_SECONDS = 4.0
BINDING_COOKIE = "lifescape_oauth_binding"
# Client ID Metadata Documents (MCP 2026-07-28 client registration, BUI-2361): the whole fetch,
# redirects included, gets this long, and a document may be this large.
CIMD_TIMEOUT_SECONDS = 5.0
CIMD_MAX_BYTES = 64 * 1024
CIMD_MAX_REDIRECTS = 3

# GitHub login: alphanumerics and single inner hyphens, up to 39 characters.
GITHUB_LOGIN_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
GITHUB_ID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")
# A visitor's ``sub``: this and the account ID. A login has no colon, so it is never one.
SUBJECT_PREFIX = "github:"
CHALLENGE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")

Kind = Literal["client", "state", "code", "refresh", "access"]
# One explicit type per signed value (RFC 8725 §3.11); access tokens use RFC 9068 ``at+jwt``.
TYP: dict[Kind, str] = {
    "client": "lifescape-client+jwt",
    "state": "lifescape-state+jwt",
    "code": "lifescape-code+jwt",
    "refresh": "lifescape-refresh+jwt",
    "access": "at+jwt",
}


class OAuthConfigError(ValueError):
    """A required OAuth setting is missing or unusable; the server must not start.

    ``missing`` and ``invalid`` name the variables (never their values).
    """

    def __init__(
        self, message: str, *, missing: tuple[str, ...] = (), invalid: tuple[str, ...] = ()
    ) -> None:
        super().__init__(message)
        self.missing = missing
        self.invalid = invalid


class GitHubSignInError(Exception):
    """GitHub did not confirm who signed in."""


@dataclass(frozen=True)
class OAuthSettings:
    owner_login: str
    github_client_id: str
    github_client_secret: str
    signing_key: str
    open_signup: bool = False
    owner_id: int | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> OAuthSettings:
        """Read the settings, naming every missing or unusable variable in one error."""
        values = {name: env.get(name, "").strip() for name in REQUIRED_ENV}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise OAuthConfigError(
                f"Lifescape OAuth needs {', '.join(missing)}; set it and restart",
                missing=tuple(missing),
            )
        problems: dict[str, str] = {}
        if not GITHUB_LOGIN_PATTERN.match(values[OWNER_ENV]):
            problems[OWNER_ENV] = f"{OWNER_ENV} is not a GitHub login: {values[OWNER_ENV]!r}"
        if len(values[SIGNING_KEY_ENV]) < MIN_SIGNING_KEY_LENGTH:
            problems[SIGNING_KEY_ENV] = (
                f"{SIGNING_KEY_ENV} must be at least {MIN_SIGNING_KEY_LENGTH} characters "
                "(for example the output of `openssl rand -base64 48`)"
            )
        owner_id = env.get(OWNER_ID_ENV, "").strip()
        if owner_id and not GITHUB_ID_PATTERN.fullmatch(owner_id):
            problems[OWNER_ID_ENV] = f"{OWNER_ID_ENV} is not a GitHub account ID: {owner_id!r}"
        signup = env.get(SIGNUP_ENV, "").strip()
        if signup not in ("", SIGNUP_OWNER, SIGNUP_OPEN):
            problems[SIGNUP_ENV] = (
                f"{SIGNUP_ENV} must be {SIGNUP_OPEN} (any GitHub login signs in) or "
                f"{SIGNUP_OWNER} (only {OWNER_ENV}), or unset for {SIGNUP_OWNER}"
            )
        if problems:
            raise OAuthConfigError("; ".join(problems.values()), invalid=tuple(problems))
        return cls(
            owner_login=values[OWNER_ENV],
            github_client_id=values[GITHUB_CLIENT_ID_ENV],
            github_client_secret=values[GITHUB_CLIENT_SECRET_ENV],
            signing_key=values[SIGNING_KEY_ENV],
            open_signup=signup == SIGNUP_OPEN,
            owner_id=int(owner_id) if owner_id else None,
        )


class GrantLedger(Protocol):
    """Records the codes and refresh tokens already exchanged.

    ``claim_grant`` returns True on the first claim of ``grant_id`` only, and raises when the
    record cannot be read or written, so a replay is never taken for a first use.
    """

    def claim_grant(self, grant_id: str, expires_at: float) -> bool: ...


class SpentGrants:
    """Codes and refresh tokens already exchanged, in this process only.

    Right for a server that runs as one process. A hosted server runs as many replicas, and a
    replica that did not see the first exchange would accept a replay until the grant expires;
    it uses the database ledger every replica shares instead.
    """

    def __init__(self) -> None:
        self._spent: dict[str, float] = {}

    def claim_grant(self, grant_id: str, expires_at: float) -> bool:
        """True on the first claim of ``grant_id`` only."""
        now = time.time()
        self._spent = {key: until for key, until in self._spent.items() if until > now}
        if grant_id in self._spent:
            return False
        self._spent[grant_id] = expires_at
        return True


# ------------------------------------------------------------------ redirects


def _loopback_redirect(value: str) -> tuple[str, int | None] | None:
    """(host, port) of a canonical ``http://localhost|127.0.0.1[:port]/callback``, else None."""
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "http"
        or parts.hostname not in LOOPBACK_REDIRECT_HOSTS
        or parts.path != LOOPBACK_REDIRECT_PATH
        or parts.query
        or parts.fragment
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    return parts.hostname, port


def _chatgpt_redirect(value: str) -> bool:
    """ChatGPT's stable callback, or ``https://chatgpt.com/connector/oauth/{callback_id}``."""
    if value == CHATGPT_REDIRECT_URI:
        return True
    callback_id = value.removeprefix(CHATGPT_CALLBACK_PREFIX)
    return callback_id != value and CHATGPT_CALLBACK_ID_PATTERN.fullmatch(callback_id) is not None


def allowed_redirect(value: str) -> bool:
    """Claude's or ChatGPT's hosted callback, or a loopback callback (Claude Code, Desktop)."""
    return (
        value == CLAUDE_REDIRECT_URI
        or _chatgpt_redirect(value)
        or _loopback_redirect(value) is not None
    )


class OwnerClient(OAuthClientInformationFull):
    """A registered client; a loopback redirect matches whatever its port (RFC 8252 §7.3)."""

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        if redirect_uri is not None:
            requested = _loopback_redirect(str(redirect_uri))
            registered = [_loopback_redirect(str(uri)) for uri in self.redirect_uris or []]
            if requested is not None and any(
                entry is not None and entry[0] == requested[0] for entry in registered
            ):
                return redirect_uri
        return super().validate_redirect_uri(redirect_uri)


# ------------------------------------------------ client ID metadata documents


class ClientMetadataError(Exception):
    """A Client ID Metadata Document, or the redirect asked for, is refused."""

    def __init__(self, error: Literal["invalid_client", "invalid_request"], message: str) -> None:
        super().__init__(message)
        self.error = error
        self.message = message


# The client ``/authorize`` verified from its metadata document, for the SDK handler it calls.
_VERIFIED_CLIENT: ContextVar[OwnerClient | None] = ContextVar(
    "lifescape_verified_metadata_client", default=None
)


def _public_host(host: str) -> bool:
    """A DNS name that is not local by its text: no IP literal, no ``localhost``, no single
    label. ``PublicAddressTransport`` checks the addresses it resolves to."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    return "." in host and host != "localhost" and not host.endswith((".localhost", "."))


def _global_address(value: str) -> bool:
    """An address on the public internet: not private, loopback, link-local, reserved or
    shared, and not an IPv4-mapped IPv6 form of one."""
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


Resolver = Callable[[str, int], Awaitable[list[str]]]


async def _resolve(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to, for a TCP connection on ``port``."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


class PublicAddressTransport(httpx2.AsyncBaseTransport):
    """Fetches only from public addresses, so a client ID cannot reach this network (SSRF).

    It resolves the host once, refuses it unless every address is global, and connects to the
    checked address, so a second lookup (DNS rebinding) cannot change it. The ``Host`` header
    and the TLS server name stay the host name, so the certificate is checked against it.
    """

    def __init__(
        self, inner: httpx2.AsyncBaseTransport | None = None, resolve: Resolver | None = None
    ) -> None:
        self._inner = httpx2.AsyncHTTPTransport() if inner is None else inner
        self._resolve = _resolve if resolve is None else resolve

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        host = request.url.host
        try:
            addresses = await self._resolve(host, request.url.port or 443)
        except (OSError, UnicodeError) as error:
            # ``getaddrinfo`` encodes the host with the ``idna`` codec, which raises
            # ``UnicodeError`` (not ``OSError``) for an empty or over-long label.
            raise ClientMetadataError(
                "invalid_client", "the client metadata host does not resolve"
            ) from error
        if not addresses or not all(_global_address(address) for address in addresses):
            raise ClientMetadataError(
                "invalid_client",
                "the client metadata host resolves to an address that is not public",
            )
        pinned = httpx2.Request(
            request.method,
            request.url.copy_with(host=addresses[0]),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": host},
        )
        return await self._inner.handle_async_request(pinned)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _https_url(value: str) -> bool:
    """An ``https`` URL on a public host and a usable port, with no user, password or
    fragment."""
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and port != 0
        and _public_host(parts.hostname or "")
        and "#" not in value
        and parts.username is None
        and parts.password is None
    )


def cimd_client_id(value: str) -> bool:
    """Whether a client ID is a Client ID Metadata Document URL: ``https``, a public host, and a
    path without ``.`` or ``..`` segments (draft-ietf-oauth-client-id-metadata-document §3)."""
    path = urlsplit(value).path
    segments = path.split("/")
    return (
        _https_url(value) and path not in ("", "/") and "." not in segments and ".." not in segments
    )


def _listed_redirect(requested: str, listed: list[str]) -> bool:
    """``requested`` is in ``listed`` exactly, or both are loopback callbacks on one host
    (any port, RFC 8252 §7.3, as ``OwnerClient`` matches them)."""
    if requested in listed:
        return True
    loopback = _loopback_redirect(requested)
    return loopback is not None and any(
        entry is not None and entry[0] == loopback[0]
        for entry in (_loopback_redirect(uri) for uri in listed)
    )


async def _read_capped(response: httpx2.Response) -> bytes:
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > CIMD_MAX_BYTES:
        raise ClientMetadataError("invalid_client", "the client metadata document is too large")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > CIMD_MAX_BYTES:
            raise ClientMetadataError("invalid_client", "the client metadata document is too large")
    return bytes(body)


def _metadata_redirects(client_id: str, document: object) -> tuple[str, list[str]]:
    """The client name and the listed redirects this server allows, from a valid document."""
    if not isinstance(document, dict):
        raise ClientMetadataError("invalid_client", "the client metadata is not a JSON object")
    if document.get("client_id") != client_id:
        raise ClientMetadataError(
            "invalid_client", "the client metadata document's client_id is not its URL"
        )
    name = document.get("client_name")
    if not isinstance(name, str) or not name:
        raise ClientMetadataError("invalid_client", "the client metadata has no client_name")
    redirects = document.get("redirect_uris")
    if (
        not isinstance(redirects, list)
        or not redirects
        or not all(isinstance(uri, str) for uri in redirects)
    ):
        raise ClientMetadataError(
            "invalid_client", "the client metadata's redirect_uris is not a list of URLs"
        )
    # A public client only. ChatGPT's document prefers private_key_jwt but lists "none"
    # in token_endpoint_auth_methods_supported; such a client signs in with PKCE, no secret.
    supported = document.get("token_endpoint_auth_methods_supported")
    can_use_none = isinstance(supported, list) and "none" in supported
    if document.get("token_endpoint_auth_method", "none") != "none" and not can_use_none:
        raise ClientMetadataError(
            "invalid_client", "token_endpoint_auth_method must be none (a public client)"
        )
    # A document cannot widen the redirects ``/register`` allows: it is hosted by its client.
    allowed = [uri for uri in redirects if allowed_redirect(uri)]
    if not allowed:
        raise ClientMetadataError(
            "invalid_client", "the client metadata lists no redirect this server allows"
        )
    return name[:100], allowed


# ------------------------------------------------------------- signed claims


class _Claims(BaseModel):
    jti: str
    iat: int


class _ClientClaims(_Claims):
    ru: list[str]
    am: str


class _StateClaims(_Claims):
    exp: int
    cid: str
    ru: str
    rx: bool
    cc: str
    sc: list[str]
    cs: str | None = None


class _CodeClaims(_Claims):
    exp: int
    sub: str
    cid: str
    ru: str
    rx: bool
    cc: str
    sc: list[str]


class _RefreshClaims(_Claims):
    exp: int
    sub: str
    cid: str
    sc: list[str]


class _AccessClaims(_Claims):
    exp: int
    iss: str
    aud: str
    sub: str
    client_id: str
    scope: str


def _binding(state: str) -> str:
    """Cookie value that ties a sign-in state to the browser that started it."""
    digest = hashlib.sha256(state.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


# The site's tab icons (served by ``lifescape.web``) and footer line on the sign-in pages.
_ICON_LINKS = (
    '<link rel="icon" href="/favicon.ico" sizes="48x48">'
    '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
)
COPYRIGHT = "© 2026 BuildProven. All rights reserved."


def _error_page(status: int, title: str, message: str) -> HTMLResponse:
    body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title>{_ICON_LINKS}</head>"
        f"<body><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>"
        f"<footer><p>{COPYRIGHT}</p></footer></body></html>"
    )
    return HTMLResponse(
        body,
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            # img-src 'self' lets the browser load the site's own tab icon and nothing else.
            "Content-Security-Policy": "default-src 'none'; img-src 'self'",
            "X-Content-Type-Options": "nosniff",
        },
    )


class _RegistrationError(BaseModel):
    error: RegistrationErrorCode
    error_description: str


def _registration_error(error: RegistrationErrorCode, description: str) -> Response:
    return PydanticJSONResponse(
        content=_RegistrationError(error=error, error_description=description),
        status_code=400,
        headers={"Cache-Control": "no-store"},
    )


class GitHubAccount(NamedTuple):
    """Who GitHub says signed in: the login can change hands, the numeric ID cannot."""

    login: str
    id: int


def _github_account(response: httpx2.Response) -> GitHubAccount:
    login = _github_text(response, "login")
    account_id = response.json().get("id")
    if type(account_id) is not int or account_id < 1:
        raise GitHubSignInError("GitHub's answer has no id")
    return GitHubAccount(login=login, id=account_id)


def _github_text(response: httpx2.Response, name: str) -> str:
    if response.status_code != 200:
        raise GitHubSignInError(f"GitHub answered {response.status_code}")
    try:
        body = response.json()
    except ValueError as error:
        raise GitHubSignInError("GitHub answered with something other than JSON") from error
    value = body.get(name) if isinstance(body, dict) else None
    if not isinstance(value, str) or not value:
        raise GitHubSignInError(f"GitHub's answer has no {name}")
    return value


class OwnerAuthorizationServer(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """The authorization server and the token verifier for one owner, and, with signup open,
    for every GitHub user.

    ``issuer`` is the origin serving the OAuth endpoints; ``resource`` is the MCP resource
    identifier every access token is issued for (its ``aud``). ``grants`` records spent codes
    and refresh tokens; unset, they are recorded in this process (``SpentGrants``).
    """

    def __init__(
        self,
        settings: OAuthSettings,
        *,
        issuer: str,
        resource: str,
        grants: GrantLedger | None = None,
        github_transport: httpx2.AsyncBaseTransport | None = None,
        metadata_transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._issuer = issuer
        self._resource = resource
        self._github_transport = github_transport
        # Unset, each metadata document fetch gets a ``PublicAddressTransport``; tests replace it.
        self._metadata_transport = metadata_transport
        self._spent: GrantLedger = SpentGrants() if grants is None else grants
        self._callback_url = f"{issuer}{GITHUB_CALLBACK_PATH}"
        self._authorize_handler = AuthorizationHandler(self)
        self._token_handler = TokenHandler(self, ClientAuthenticator(self))
        self._metadata = OAuthMetadata.model_validate(
            {
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}{AUTHORIZE_PATH}",
                "token_endpoint": f"{issuer}{TOKEN_PATH}",
                "registration_endpoint": f"{issuer}{REGISTER_PATH}",
                "scopes_supported": [SCOPE],
                "response_types_supported": ["code"],
                "grant_types_supported": list(GRANT_TYPES),
                "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
                "code_challenge_methods_supported": ["S256"],
                "client_id_metadata_document_supported": True,
                # RFC 9207: every authorization response redirect carries ``iss``; ChatGPT
                # uses its stable redirect only when the server says so.
                "authorization_response_iss_parameter_supported": True,
            }
        )

    # --------------------------------------------------------- signed values

    def _audience(self, kind: Kind) -> str:
        return self._resource if kind == "access" else f"urn:lifescape:{kind}"

    def _sign(self, kind: Kind, claims: Mapping[str, Any], lifetime: int | None) -> str:
        now = int(time.time())
        payload: dict[str, Any] = {
            **claims,
            "iss": self._issuer,
            "aud": self._audience(kind),
            "iat": now,
            "jti": secrets.token_urlsafe(16),
        }
        if lifetime is not None:
            payload["exp"] = now + lifetime
        return jwt.encode(
            payload, self._settings.signing_key, algorithm="HS256", headers={"typ": TYP[kind]}
        )

    def _open[M: _Claims](self, kind: Kind, token: str, model: type[M]) -> M | None:
        """The claims of a value this server signed as ``kind``, else None."""
        required = ["iss", "aud", "iat", "jti"] + ([] if kind == "client" else ["exp"])
        try:
            decoded = jwt.decode_complete(
                token,
                self._settings.signing_key,
                algorithms=["HS256"],
                audience=self._audience(kind),
                issuer=self._issuer,
                options={"require": required},
            )
        except jwt.PyJWTError:
            return None
        if decoded["header"].get("typ") != TYP[kind]:
            return None
        try:
            return model.model_validate(decoded["payload"])
        except ValidationError:
            return None

    def _client_secret(self, client_id: str) -> str:
        key = self._settings.signing_key.encode()
        digest = hmac.new(key, f"client-secret:{client_id}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")

    def _is_owner(self, account: GitHubAccount) -> bool:
        if self._settings.owner_id is not None:
            return account.id == self._settings.owner_id
        return account.login.lower() == self._settings.owner_login.lower()

    def _subject(self, account: GitHubAccount) -> str | None:
        """The ``sub`` a GitHub account signs in as, or None when it may not sign in."""
        if self._is_owner(account):
            return self._settings.owner_login
        return f"{SUBJECT_PREFIX}{account.id}" if self._settings.open_signup else None

    def _admits(self, subject: str) -> bool:
        """Whether a token for ``subject`` is good now: closing signup refuses every token
        given to anyone but the owner while it was open. A ``sub`` that is a visitor's login
        (issued before BUI-2773) names no account, so that user signs in again."""
        if subject == self._settings.owner_login:
            return True
        return (
            self._settings.open_signup
            and subject.startswith(SUBJECT_PREFIX)
            and GITHUB_ID_PATTERN.fullmatch(subject.removeprefix(SUBJECT_PREFIX)) is not None
        )

    # ------------------------------------------------- SDK provider protocol

    def _client(self, client_id: str, claims: _ClientClaims) -> OwnerClient:
        secret = None if claims.am == "none" else self._client_secret(client_id)
        return OwnerClient.model_validate(
            {
                "client_id": client_id,
                "client_id_issued_at": claims.iat,
                "client_secret": secret,
                "client_secret_expires_at": None if secret is None else 0,
                "redirect_uris": claims.ru,
                "token_endpoint_auth_method": claims.am,
                "grant_types": list(GRANT_TYPES),
                "response_types": ["code"],
                "scope": SCOPE,
            }
        )

    def _metadata_client(
        self, client_id: str, redirects: list[str] | None, name: str | None = None
    ) -> OwnerClient:
        """A public client for a metadata document URL (CIMD), with the verified redirects."""
        return OwnerClient.model_validate(
            {
                "client_id": client_id,
                "client_name": name,
                "client_secret": None,
                "redirect_uris": redirects,
                "token_endpoint_auth_method": "none",
                "grant_types": list(GRANT_TYPES),
                "response_types": ["code"],
                "scope": SCOPE,
            }
        )

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if cimd_client_id(client_id):
            # ``authorize_endpoint`` verified the document for this request. Elsewhere (the
            # token endpoint) the client is public and has no redirects: a code or refresh
            # token signed for this client ID, and PKCE, prove it.
            verified = _VERIFIED_CLIENT.get()
            if verified is not None and verified.client_id == client_id:
                return verified
            return self._metadata_client(client_id, None)
        # The signature proves ``register`` checked these redirects and the auth method.
        claims = self._open("client", client_id, _ClientClaims)
        return None if claims is None else self._client(client_id, claims)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        raise NotImplementedError(
            "clients register through OwnerAuthorizationServer.register, which signs the "
            "client ID; the SDK registration handler is not mounted"
        )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if params.resource is not None and params.resource.rstrip("/") != self._resource:
            raise AuthorizeError("invalid_target", "resource is not this MCP server")
        if not CHALLENGE_PATTERN.match(params.code_challenge):
            raise AuthorizeError("invalid_request", "code_challenge must be an S256 challenge")
        if params.state is not None and len(params.state) > MAX_CLIENT_STATE:
            raise AuthorizeError("invalid_request", "state is too long")
        state = self._sign(
            "state",
            {
                "cid": client.client_id,
                "ru": str(params.redirect_uri),
                "rx": params.redirect_uri_provided_explicitly,
                "cc": params.code_challenge,
                "sc": params.scopes or [SCOPE],
                "cs": params.state,
            },
            STATE_SECONDS,
        )
        query = urlencode(
            {
                "client_id": self._settings.github_client_id,
                "redirect_uri": self._callback_url,
                "state": state,
                # With signup open, a visitor with no GitHub account may create one there.
                "allow_signup": "true" if self._settings.open_signup else "false",
            }
        )
        return f"{GITHUB_AUTHORIZE_URL}?{query}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        claims = self._open("code", authorization_code, _CodeClaims)
        if claims is None or claims.cid != client.client_id:
            return None
        # Spent before the SDK checks the verifier, so a stolen code allows one guess.
        if not self._spent.claim_grant(f"code:{claims.jti}", claims.exp):
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=claims.sc,
            expires_at=claims.exp,
            client_id=claims.cid,
            code_challenge=claims.cc,
            redirect_uri=AnyUrl(claims.ru),
            redirect_uri_provided_explicitly=claims.rx,
            resource=self._resource,
            subject=claims.sub,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        subject = authorization_code.subject or ""
        if not self._admits(subject):
            raise TokenError(
                "invalid_grant", "the authorization code is not for a user who can sign in"
            )
        return self._issue(authorization_code.client_id, authorization_code.scopes, subject=subject)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        claims = self._open("refresh", refresh_token, _RefreshClaims)
        if claims is None or claims.cid != client.client_id:
            return None
        if not self._spent.claim_grant(f"refresh:{claims.jti}", claims.exp):
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=claims.cid,
            scopes=claims.sc,
            expires_at=claims.exp,
            resource=self._resource,
            subject=claims.sub,
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        subject = refresh_token.subject or ""
        if not self._admits(subject):
            raise TokenError("invalid_grant", "the refresh token is not for a user who can sign in")
        return self._issue(refresh_token.client_id, scopes, subject=subject)

    async def load_access_token(self, token: str) -> AccessToken | None:
        claims = self._open("access", token, _AccessClaims)
        if claims is None or not self._admits(claims.sub):
            return None
        return AccessToken(
            token=token,
            client_id=claims.client_id,
            scopes=claims.scope.split(),
            expires_at=claims.exp,
            resource=claims.aud,
            subject=claims.sub,
            claims={"iss": claims.iss},
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        raise NotImplementedError("token revocation is not offered: the endpoint is not mounted")

    async def verify_token(self, token: str) -> AccessToken | None:
        """``TokenVerifier`` for the resource server (BUI-1901)."""
        return await self.load_access_token(token)

    def _issue(
        self, client_id: str, scopes: list[str], *, subject: str | None = None
    ) -> OAuthToken:
        """Tokens for ``subject``; unset, for the owner."""
        subject = self._settings.owner_login if subject is None else subject
        access = self._sign(
            "access",
            {"sub": subject, "client_id": client_id, "scope": " ".join(scopes)},
            ACCESS_TOKEN_SECONDS,
        )
        refresh = self._sign(
            "refresh", {"sub": subject, "cid": client_id, "sc": scopes}, REFRESH_TOKEN_SECONDS
        )
        return OAuthToken(
            access_token=access,
            expires_in=ACCESS_TOKEN_SECONDS,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    # ------------------------------------------------------------- endpoints

    async def register(self, request: Request) -> Response:
        """RFC 7591 dynamic client registration; the client ID is the signed registration."""
        try:
            metadata = OAuthClientMetadata.model_validate_json(await request.body())
        except ValidationError as error:
            return _registration_error("invalid_client_metadata", stringify_pydantic_error(error))
        redirects = [str(uri) for uri in metadata.redirect_uris or []]
        if (
            not redirects
            or len(redirects) > MAX_REDIRECT_URIS
            or not all(allowed_redirect(uri) for uri in redirects)
        ):
            return _registration_error(
                "invalid_redirect_uri",
                f"redirect_uris must list up to {MAX_REDIRECT_URIS} of {CLAUDE_REDIRECT_URI}, "
                f"{CHATGPT_REDIRECT_URI}, {CHATGPT_CALLBACK_PREFIX}<callback_id>, "
                f"http://localhost[:port]{LOOPBACK_REDIRECT_PATH} or "
                f"http://127.0.0.1[:port]{LOOPBACK_REDIRECT_PATH}",
            )
        method = metadata.token_endpoint_auth_method or "client_secret_post"
        if method not in AUTH_METHODS:
            return _registration_error(
                "invalid_client_metadata",
                f"token_endpoint_auth_method must be one of {', '.join(AUTH_METHODS)}",
            )
        if "authorization_code" not in metadata.grant_types or not set(
            metadata.grant_types
        ).issubset(GRANT_TYPES):
            return _registration_error(
                "invalid_client_metadata",
                "grant_types must include authorization_code and may add refresh_token",
            )
        if set(metadata.response_types) != {"code"}:
            return _registration_error("invalid_client_metadata", "response_types must be code")
        if metadata.scope is not None and set(metadata.scope.split()) != {SCOPE}:
            return _registration_error("invalid_client_metadata", f"scope must be {SCOPE}")
        client_id = self._sign("client", {"ru": redirects, "am": method}, None)
        claims = _ClientClaims(jti="", iat=int(time.time()), ru=redirects, am=method)
        name = metadata.client_name[:100] if metadata.client_name else None
        registered = self._client(client_id, claims).model_copy(update={"client_name": name})
        return PydanticJSONResponse(
            content=registered, status_code=201, headers={"Cache-Control": "no-store"}
        )

    async def token_endpoint(self, request: Request) -> Response:
        """The SDK token handler, answering 503 ``temporarily_unavailable`` (RFC 6749 §5.2 style
        error body, ``Retry-After``) when the spent-grant record cannot be reached.

        The grant is refused, never issued, without the record (``GrantLedger``); the client
        may retry the same code or refresh token, since it was not marked spent.
        """
        try:
            response: Response = await self._token_handler.handle(request)
        except StoreError:
            # The error text can name the database host; the answer does not.
            return JSONResponse(
                {
                    "error": "temporarily_unavailable",
                    "error_description": "the grant record is unreachable; try again shortly",
                },
                status_code=503,
                headers={"Cache-Control": "no-store", "Retry-After": "5"},
            )
        return response

    async def authorize_endpoint(self, request: Request) -> Response:
        """The SDK authorization handler, plus the cookie that binds sign-in to this browser.

        A client ID that is a metadata document URL is verified first (``_verify_metadata``);
        a refusal is an error page, never a redirect to the URI the request named.
        """
        params = request.query_params if request.method == "GET" else await request.form()
        client_id = params.get("client_id")
        verified: OwnerClient | None = None
        if isinstance(client_id, str) and cimd_client_id(client_id):
            redirect = params.get("redirect_uri")
            try:
                verified = await self._verify_metadata(
                    client_id, redirect if isinstance(redirect, str) else None
                )
            except ClientMetadataError as error:
                return _error_page(400, "Sign-in refused", f"{error.error}: {error.message}.")
        reset = _VERIFIED_CLIENT.set(verified)
        try:
            response = await self._authorize_handler.handle(request)
        finally:
            _VERIFIED_CLIENT.reset(reset)
        location = response.headers.get("location", "")
        if (
            response.status_code == 302
            and not location.startswith(f"{GITHUB_AUTHORIZE_URL}?")
            and "error" in parse_qs(urlsplit(location).query)
        ):
            # An error redirect to the client (built by the SDK) names this issuer too (RFC 9207).
            response.headers["location"] = construct_redirect_uri(location, iss=self._issuer)
        if response.status_code == 302 and location.startswith(f"{GITHUB_AUTHORIZE_URL}?"):
            state = parse_qs(urlsplit(location).query)["state"][0]
            response.set_cookie(
                BINDING_COOKIE,
                _binding(state),
                max_age=STATE_SECONDS,
                path=GITHUB_CALLBACK_PATH,
                secure=self._issuer.startswith("https://"),
                httponly=True,
                samesite="lax",
            )
        return response

    async def _verify_metadata(self, client_id: str, redirect: str | None) -> OwnerClient:
        """The client a metadata document describes, when it lists ``redirect`` (or, with no
        ``redirect``, the SDK picks its only one); ``ClientMetadataError`` otherwise."""
        name, redirects = _metadata_redirects(client_id, await self._fetch_metadata(client_id))
        if redirect is not None and not (
            allowed_redirect(redirect) and _listed_redirect(redirect, redirects)
        ):
            raise ClientMetadataError(
                "invalid_request", "redirect_uri is not listed in the client metadata document"
            )
        return self._metadata_client(client_id, redirects, name)

    async def _fetch_metadata(self, client_id: str) -> object:
        """The JSON at ``client_id``: HTTPS only, every redirect too, within the time and size
        limits (``CIMD_*``)."""
        url = client_id
        try:
            async with (
                asyncio.timeout(CIMD_TIMEOUT_SECONDS),
                httpx2.AsyncClient(
                    transport=(
                        PublicAddressTransport()
                        if self._metadata_transport is None
                        else self._metadata_transport
                    ),
                    timeout=CIMD_TIMEOUT_SECONDS,
                    follow_redirects=False,
                ) as client,
            ):
                for _ in range(CIMD_MAX_REDIRECTS + 1):
                    async with client.stream(
                        "GET", url, headers={"Accept": "application/json"}
                    ) as response:
                        if response.is_redirect:
                            url = str(response.url.join(response.headers["location"]))
                            if not _https_url(url):
                                raise ClientMetadataError(
                                    "invalid_client",
                                    "the client metadata document redirects to a URL that is "
                                    "not HTTPS on a public host",
                                )
                            continue
                        if response.status_code != 200:
                            raise ClientMetadataError(
                                "invalid_client",
                                f"the client metadata document answered {response.status_code}",
                            )
                        body = await _read_capped(response)
                        break
                else:
                    raise ClientMetadataError(
                        "invalid_client", "the client metadata document redirects too many times"
                    )
        except (TimeoutError, httpx2.TimeoutException) as error:
            raise ClientMetadataError(
                "invalid_client", "the client metadata document did not answer in time"
            ) from error
        except (httpx2.HTTPError, httpx2.InvalidURL) as error:
            raise ClientMetadataError(
                "invalid_client",
                f"the client metadata document could not be read: {type(error).__name__}",
            ) from error
        try:
            return json.loads(body)
        except (ValueError, RecursionError) as error:
            # RecursionError: nesting deeper than the parser's limit, within the size cap.
            raise ClientMetadataError(
                "invalid_client", "the client metadata document is not usable JSON"
            ) from error

    async def github_callback(self, request: Request) -> Response:
        """Finish sign-in: the owner's GitHub account, or with signup open any GitHub account,
        gets an authorization code for its ``sub`` (``_subject``)."""
        params = request.query_params
        sealed = params.get("state", "")
        state = self._open("state", sealed, _StateClaims) if sealed else None
        if state is None:
            return self._refuse(400, "The sign-in response is incomplete or was not issued here.")
        cookie = request.cookies.get(BINDING_COOKIE, "")
        if not hmac.compare_digest(cookie.encode(), _binding(sealed).encode()):
            return self._refuse(
                400,
                "The sign-in did not start in this browser. Start it again from claude.ai and "
                "finish it in the same browser, without switching apps or windows.",
            )
        code = params.get("code", "")
        if "error" in params or not code:
            return self._refuse(400, "GitHub did not complete the sign-in.")
        try:
            account = await self._github_account(code)
        except GitHubSignInError as error:
            return self._refuse(502, f"GitHub could not confirm who you are ({error}). Try again.")
        subject = self._subject(account)
        if subject is None:
            return self._refuse(
                403, "This server serves only its owner. Sign in with the owner's GitHub account."
            )
        # The state is signed only after the SDK matched ``ru`` to a registered redirect.
        authorization_code = self._sign(
            "code",
            {
                "sub": subject,
                "cid": state.cid,
                "ru": state.ru,
                "rx": state.rx,
                "cc": state.cc,
                "sc": state.sc,
            },
            CODE_SECONDS,
        )
        target = construct_redirect_uri(
            state.ru, code=authorization_code, state=state.cs, iss=self._issuer
        )
        response = RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store"})
        self._clear_binding(response)
        return response

    def _refuse(self, status: int, message: str) -> Response:
        response = _error_page(status, "Sign-in refused", message)
        self._clear_binding(response)
        return response

    def _clear_binding(self, response: Response) -> None:
        response.delete_cookie(
            BINDING_COOKIE,
            path=GITHUB_CALLBACK_PATH,
            secure=self._issuer.startswith("https://"),
            httponly=True,
            samesite="lax",
        )

    async def _github_account(self, code: str) -> GitHubAccount:
        """Exchange GitHub's code for a GitHub token, then read the account it belongs to."""
        try:
            async with httpx2.AsyncClient(
                transport=self._github_transport, timeout=GITHUB_TIMEOUT_SECONDS
            ) as client:
                exchange = await client.post(
                    GITHUB_TOKEN_URL,
                    json={
                        "client_id": self._settings.github_client_id,
                        "client_secret": self._settings.github_client_secret,
                        "code": code,
                        "redirect_uri": self._callback_url,
                    },
                    headers={"Accept": "application/json"},
                )
                github_token = _github_text(exchange, "access_token")
                user = await client.get(
                    GITHUB_USER_URL,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {github_token}",
                        "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "lifescape-oauth",
                    },
                )
                return _github_account(user)
        except httpx2.HTTPError as error:
            raise GitHubSignInError(
                f"GitHub could not be reached: {type(error).__name__}"
            ) from error

    def routes(self) -> list[Route]:
        """The authorization-server routes, to mount beside the MCP resource server."""
        cors = Middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_methods=["POST", "OPTIONS"],
            allow_headers=["content-type", "authorization"],
        )
        body_limit = Middleware(
            RequestBodyLimitMiddleware, max_body_size=DEFAULT_MAX_REQUEST_BODY_SIZE
        )
        return [
            Route(
                METADATA_PATH,
                endpoint=cors_middleware(
                    MetadataHandler(self._metadata).handle, ["GET", "OPTIONS"]
                ),
                methods=["GET", "OPTIONS"],
            ),
            Route(
                AUTHORIZE_PATH,
                endpoint=self.authorize_endpoint,
                methods=["GET", "POST"],
                middleware=[body_limit],
            ),
            Route(
                TOKEN_PATH,
                endpoint=self.token_endpoint,
                methods=["POST", "OPTIONS"],
                middleware=[cors, body_limit],
            ),
            Route(
                REGISTER_PATH,
                endpoint=self.register,
                methods=["POST", "OPTIONS"],
                middleware=[cors, body_limit],
            ),
            Route(GITHUB_CALLBACK_PATH, endpoint=self.github_callback, methods=["GET"]),
        ]
