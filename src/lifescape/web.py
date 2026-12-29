"""Local browser workspace for guided retirement comparisons."""

from __future__ import annotations

import csv
import io
import os
import shutil
import threading
import time
import webbrowser
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, Literal, TypedDict
from urllib.parse import urlsplit
from uuid import uuid4

import uvicorn
import yaml
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as ApiPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.applications import Starlette
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from lifescape.config import load_metrics, load_sources
from lifescape.discovery import (
    DEFAULT_RECOMMENDATION_LIMIT,
    MINIMUM_SERVING_POPULATION,
    REGIONS,
    SCORED_FIELDS,
    SIGNED_FIELDS,
    STATE_REGIONS,
    CatalogUnavailableError,
    DiscoveryError,
    DiscoveryService,
    PlaceCatalog,
    SearchProfile,
    load_catalog,
)
from lifescape.evidence import validate_unique_headers
from lifescape.mcp_http import create_hosted_mcp_app
from lifescape.models import GateState, MetricDefinition, RunResult
from lifescape.pipeline import execute_run
from lifescape.research import (
    ClaudeDiscoveryProvider,
    DiscoveryProvider,
    FetchedPromotionRequest,
    PromotionRequest,
    PromotionResult,
    RejectionRequest,
    ResearchError,
    ResearchPacket,
    ResearchSelectionRequest,
    ReviewDecision,
    ReviewRecord,
    SearchBrief,
    create_packet,
    export_approved_evidence,
    export_approved_manifest,
    promote_evidence,
    promote_fetched_evidence,
    readiness_for,
    reject_evidence,
    require_complete_packet_evidence,
    select_packet_leads,
    state_for,
)
from lifescape.research_sources import (
    ConnectorEvidenceProvider,
    EvidenceFetchResult,
    ResearchEvidenceProvider,
)
from lifescape.research_workspace import FetchSnapshot, ResearchWorkspace, StoredResearchPacket
from lifescape.resources import bundled_benchmark, bundled_config

MAX_EVIDENCE_BYTES = 5_000_000
MAX_RECOMMENDATION_BYTES = 65_536
BODY_LIMITS: dict[str, tuple[int, str]] = {
    "/api/evidence/inspect": (
        MAX_EVIDENCE_BYTES,
        "request exceeds the 5 MB local-app import limit",
    ),
    "/api/place-recommendations": (
        MAX_RECOMMENDATION_BYTES,
        "recommendation request exceeds the 64 KB limit",
    ),
}
# Title and description of each public page; ``templates/_site_meta.html`` turns them into the
# head's canonical URL and Open Graph and X (Twitter) card tags.
PUBLIC_PAGES: dict[str, dict[str, str]] = {
    "/": {
        "path": "/",
        "title": "Lifescape — decide where retirement still works",
        "description": (
            "Lifescape makes retirement-town decisions explainable: hard constraints eliminate, "
            "weighted evidence ranks, and uncertainty stays visible."
        ),
    },
    "/demo": {
        "path": "/demo",
        "title": "Lifescape demo — a finished retirement decision",
        "description": (
            "A completed synthetic Lifescape retirement-town decision, showing ranked, blocked, "
            "and uncertain outcomes."
        ),
    },
    "/privacy": {
        "path": "/privacy",
        "title": "Privacy policy — Lifescape",
        "description": (
            "What the hosted Lifescape server stores, who can sign in, and how to delete the data."
        ),
    },
    "/terms": {
        "path": "/terms",
        "title": "Terms — Lifescape",
        "description": (
            "Terms of use for Lifescape: research help, not advice. No warranty, limited liability."
        ),
    },
}
# Tab and home-screen icons in ``static/site``, served at the site root.
SITE_ROOT_FILES = {
    "favicon.ico": "image/x-icon",
    "favicon.svg": "image/svg+xml",
    "apple-touch-icon.png": "image/png",
    "icon-512.png": "image/png",
    "site.webmanifest": "application/manifest+json",
}
HOSTED_RUN_LIMIT = 6
HOSTED_RUN_WINDOW_SECONDS = 60.0
HOSTED_GLOBAL_RUN_LIMIT = 30
HOSTED_MAX_CONCURRENT_RUNS = 2
HOSTED_MAX_TRACKED_CLIENTS = 128
DOWNLOAD_FILES = frozenset(
    {"comparison.md", "comparison.csv", "sensitivity.csv", "lifescape.sqlite"}
)


class HostedRunGuard:
    """Bound hosted compute per process and provide an incident kill switch."""

    def __init__(
        self,
        *,
        enabled: bool,
        run_limit: int = HOSTED_RUN_LIMIT,
        window_seconds: float = HOSTED_RUN_WINDOW_SECONDS,
        global_run_limit: int = HOSTED_GLOBAL_RUN_LIMIT,
        max_concurrent: int = HOSTED_MAX_CONCURRENT_RUNS,
        max_tracked_clients: int = HOSTED_MAX_TRACKED_CLIENTS,
    ) -> None:
        self.enabled = enabled
        self.run_limit = run_limit
        self.window_seconds = window_seconds
        self.global_run_limit = global_run_limit
        self.max_concurrent = max_concurrent
        self.max_tracked_clients = max_tracked_clients
        self._active = 0
        self._global_requests: deque[float] = deque()
        self._requests: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def acquire(self, client_key: str) -> None:
        if not self.enabled:
            raise HTTPException(
                status_code=503,
                detail="hosted comparisons are temporarily disabled",
                headers={"Retry-After": "60"},
            )
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window_seconds
            while self._global_requests and self._global_requests[0] <= cutoff:
                self._global_requests.popleft()
            stale_clients = [
                key
                for key, history in self._requests.items()
                if not history or history[-1] <= cutoff
            ]
            for key in stale_clients:
                del self._requests[key]
            if self._active >= self.max_concurrent:
                raise HTTPException(
                    status_code=429,
                    detail="hosted comparison capacity is busy; try again shortly",
                    headers={"Retry-After": "5"},
                )
            if len(self._global_requests) >= self.global_run_limit:
                retry_after = max(
                    1,
                    ceil(self.window_seconds - (now - self._global_requests[0])),
                )
                raise HTTPException(
                    status_code=429,
                    detail="hosted comparison capacity is exhausted; try again shortly",
                    headers={"Retry-After": str(retry_after)},
                )
            requests = self._requests.get(client_key)
            if requests is None:
                if len(self._requests) >= self.max_tracked_clients:
                    raise HTTPException(
                        status_code=429,
                        detail="hosted comparison capacity is exhausted; try again shortly",
                        headers={"Retry-After": "60"},
                    )
                requests = deque()
                self._requests[client_key] = requests
            while requests and requests[0] <= cutoff:
                requests.popleft()
            if len(requests) >= self.run_limit:
                retry_after = max(1, ceil(self.window_seconds - (now - requests[0])))
                raise HTTPException(
                    status_code=429,
                    detail="hosted comparison limit reached; try again shortly",
                    headers={"Retry-After": str(retry_after)},
                )
            requests.append(now)
            self._global_requests.append(now)
            self._active += 1

    def release(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    @property
    def tracked_client_count(self) -> int:
        with self._lock:
            return len(self._requests)


class BodyLimitMiddleware:
    """Reject oversized per-route requests before JSON parsing or endpoint dispatch."""

    def __init__(self, app: ASGIApp, limits: dict[str, tuple[int, str]] | None = None) -> None:
        self.app = app
        self.limits = BODY_LIMITS if limits is None else limits

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = self.limits.get(scope["path"]) if scope["type"] == "http" else None
        if limit is None or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        max_bytes, message_text = limit
        body = bytearray()
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > max_bytes:
                response = JSONResponse({"detail": message_text}, status_code=413)
                await response(scope, receive, send)
                return
            more_body = message.get("more_body", False)

        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return {"type": "http.request", "body": b"", "more_body": False}
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


class HostedStaticBoundaryMiddleware:
    """Keep the public site outside the local application's API surface.

    ``owner_app`` (the hosted MCP and its authorization server, ``lifescape.mcp_http``) gets
    exactly the paths its own routes match; every other ``/api/`` path answers 404.
    """

    def __init__(self, app: ASGIApp, owner_app: Starlette | None = None) -> None:
        self.app = app
        self.owner_app = owner_app

    def _owned(self, scope: Scope) -> bool:
        if self.owner_app is None:
            return False
        return any(route.matches(scope)[0] is not Match.NONE for route in self.owner_app.routes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.owner_app is not None and scope["type"] == "http" and self._owned(scope):
            await self.owner_app(scope, receive, send)
            return
        if scope["type"] == "http" and (
            scope["path"].startswith("/api/") or scope["path"] == "/openapi.json"
        ):
            response = JSONResponse(
                {"detail": "the hosted site has no application API"},
                status_code=404,
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class WebModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppRunRequest(WebModel):
    selected_place_ids: tuple[str, ...] = ()
    purchase_budget_max: float = Field(ge=50_000, le=100_000_000)
    future_self_age: int = Field(ge=40, le=110)
    household: Literal["solo", "couple", "family"] = "couple"
    evidence_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{12}$")
    research_packet_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{12}$")

    @field_validator("selected_place_ids")
    @classmethod
    def places_are_unique(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("selected places must be unique")
        return values


class CatalogPlace(TypedDict):
    place_id: str
    name: str
    state: str
    complete_metrics: int
    present_metrics: list[str]
    total_metrics: int


def _read_evidence(
    csv_text: str, metric_ids: tuple[str, ...]
) -> tuple[list[str], list[dict[str, str]]]:
    _validate_csv_quoting(csv_text)
    try:
        reader = csv.DictReader(io.StringIO(csv_text), strict=True)
        if reader.fieldnames is None:
            raise ValueError("evidence CSV has no header")
        validate_unique_headers(reader.fieldnames)
        required = {"place_id", "place_name", "state", *metric_ids}
        missing = sorted(required - set(reader.fieldnames))
        if missing:
            raise ValueError(f"evidence CSV is missing columns: {missing}")
        rows: list[dict[str, str]] = []
        for row_number, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(f"evidence CSV row {row_number} has extra columns")
            missing_values = sorted(name for name, value in row.items() if value is None)
            if missing_values:
                raise ValueError(
                    f"evidence CSV row {row_number} is missing values for: {missing_values}"
                )
            rows.append({name: value for name, value in row.items() if value is not None})
    except csv.Error as exc:
        raise ValueError(f"evidence CSV is malformed: {exc}") from exc
    if not rows:
        raise ValueError("evidence CSV has no rows")
    return list(reader.fieldnames), rows


def _validate_csv_quoting(csv_text: str) -> None:
    """Enforce RFC-style quote placement before Python's permissive CSV parser."""
    in_quotes = False
    at_field_start = True
    after_closing_quote = False
    index = 0
    while index < len(csv_text):
        character = csv_text[index]
        if in_quotes:
            if character == '"':
                if index + 1 < len(csv_text) and csv_text[index + 1] == '"':
                    index += 2
                    continue
                in_quotes = False
                after_closing_quote = True
            index += 1
            continue
        if after_closing_quote:
            if character == "," or character in "\r\n":
                at_field_start = True
                after_closing_quote = False
            else:
                raise ValueError(
                    "evidence CSV is malformed: unexpected character after closing quote"
                )
            index += 1
            continue
        if character == '"':
            if not at_field_start:
                raise ValueError("evidence CSV is malformed: quote inside an unquoted field")
            in_quotes = True
            at_field_start = False
        elif character == "," or character in "\r\n":
            at_field_start = True
        else:
            at_field_start = False
        index += 1
    if in_quotes:
        raise ValueError("evidence CSV is malformed: unterminated quoted field")


def _catalog(rows: list[dict[str, str]], metric_ids: tuple[str, ...]) -> list[CatalogPlace]:
    places: dict[str, CatalogPlace] = {}
    for row in rows:
        place_id = row["place_id"].strip()
        if not place_id:
            raise ValueError("evidence CSV contains a blank place_id")
        present = [metric_id for metric_id in metric_ids if row.get(metric_id, "").strip()]
        complete = len(present)
        current = places.get(place_id)
        if current is None:
            places[place_id] = {
                "place_id": place_id,
                "name": row["place_name"].strip(),
                "state": row["state"].strip().upper(),
                "complete_metrics": complete,
                "present_metrics": present,
                "total_metrics": len(metric_ids),
            }
        else:
            current["present_metrics"] = sorted(set(current["present_metrics"]) | set(present))
            current["complete_metrics"] = len(current["present_metrics"])
    return sorted(places.values(), key=lambda place: (place["state"], place["name"]))


def _evidence_kind(rows: list[dict[str, str]]) -> Literal["real", "synthetic", "mixed"]:
    flags = {row.get("synthetic", "").strip().lower() for row in rows}
    if flags == {"true"}:
        return "synthetic"
    if flags == {"false"}:
        return "real"
    return "mixed"


def _filter_evidence(
    fieldnames: list[str], rows: list[dict[str, str]], selected: set[str], destination: Path
) -> None:
    filtered = [row for row in rows if row["place_id"] in selected]
    found = {row["place_id"] for row in filtered}
    if found != selected:
        raise ValueError(f"unknown selected places: {sorted(selected - found)}")
    with destination.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(filtered)


def _prepare_profile(
    source: Path,
    destination: Path,
    *,
    budget: float,
    age: int,
    household: str,
) -> None:
    profile = yaml.safe_load(source.read_text(encoding="utf-8"))
    profile["profile_version"] = "local-app-v1"
    profile["purchase_budget_max"] = budget
    profile["purchase_budget_min"] = min(float(profile["purchase_budget_min"]), budget)
    profile["future_self_ages"] = sorted({age, min(age + 10, 110), min(age + 20, 110)})
    profile["household"] = household
    destination.write_text(yaml.safe_dump(profile, sort_keys=False), encoding="utf-8")


def _response(run: RunResult, token: str, *, downloads_enabled: bool = True) -> dict[str, object]:
    places = {place.place_id: place for place in run.places}
    sensitivity = {item.place_id: item for item in run.sensitivity}
    gates_by_place: dict[str, list[dict[str, object]]] = {place_id: [] for place_id in places}
    for gate in run.gate_results:
        gates_by_place[gate.place_id].append(
            {
                "name": gate.gate_id.replace("_", " ").title(),
                "state": gate.result,
                "value": gate.raw_value,
                "threshold": gate.threshold,
                "notes": gate.notes,
            }
        )
    rankings = []
    for score in run.scores:
        place = places[score.place_id]
        stability = sensitivity[score.place_id]
        rankings.append(
            {
                "place_id": score.place_id,
                "name": place.name,
                "state": place.state,
                "rank": score.rank,
                "score": round(score.total_score, 1),
                "top_three_frequency": round(stability.top_three_frequency * 100),
                "fragile": stability.fragile,
                "criteria": [
                    {
                        "name": criterion.criterion.replace("_", " ").title(),
                        "score": round(criterion.normalized_score, 1),
                        "contribution": round(criterion.weighted_score, 2),
                    }
                    for criterion in sorted(
                        score.criteria, key=lambda item: item.weighted_score, reverse=True
                    )
                ],
                "gates": gates_by_place[score.place_id],
            }
        )
    ranked_ids = {item["place_id"] for item in rankings}
    blocked = [
        {
            "place_id": place_id,
            "name": place.name,
            "state": place.state,
            "gates": [
                gate
                for gate in gates_by_place[place_id]
                if gate["state"] in {GateState.FAIL, GateState.UNKNOWN}
            ],
        }
        for place_id, place in places.items()
        if place_id not in ranked_ids
    ]
    evidence_kind = _observation_evidence_kind(run)
    return {
        "run_id": run.run_id,
        "evaluated_as_of": run.evaluated_as_of.isoformat(),
        "evidence_through": run.evidence_through.date().isoformat(),
        "evidence_kind": evidence_kind,
        "has_synthetic": evidence_kind != "real",
        "rankings": rankings,
        "blocked": blocked,
        "downloads": (
            {name: f"/api/downloads/{token}/{name}" for name in sorted(DOWNLOAD_FILES)}
            if downloads_enabled
            else {}
        ),
    }


def _observation_evidence_kind(run: RunResult) -> Literal["real", "synthetic", "mixed"]:
    flags = {observation.source.synthetic for observation in run.observations}
    if flags == {True}:
        return "synthetic"
    if flags == {False}:
        return "real"
    return "mixed"


def _validate_mutation_origin(
    request: Request,
    *,
    trust_forwarded_proto: bool = False,
    require_origin: bool = False,
) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        if require_origin:
            raise HTTPException(status_code=403, detail="request origin is required")
        return
    parsed = urlsplit(origin)
    effective_scheme = request.url.scheme
    if trust_forwarded_proto:
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip()
        if forwarded_proto in {"http", "https"}:
            effective_scheme = forwarded_proto
    if parsed.scheme != effective_scheme or parsed.netloc != request.headers.get("host"):
        raise HTTPException(status_code=403, detail="request origin is not this local app")


def _discovery_summary(
    service: DiscoveryService | None, catalog_error: str | None
) -> dict[str, object]:
    if service is None:
        return {"available": False, "error": catalog_error}
    catalog = service.catalog
    return {
        "available": True,
        "catalog_version": catalog.catalog_version,
        "data_date": catalog.data_date,
        "serving_places": len(catalog.serving_places),
        "minimum_population": MINIMUM_SERVING_POPULATION,
        "recommendation_limit": DEFAULT_RECOMMENDATION_LIMIT,
        "regions": list(REGIONS),
        "states": sorted(STATE_REGIONS),
        "fields": [
            {
                "field": field,
                **catalog.fields[field],
                "lower": catalog.bounds[field]["lower"],
                "upper": catalog.bounds[field]["upper"],
                "signed": field in SIGNED_FIELDS,
            }
            for field in SCORED_FIELDS
        ],
    }


def _hosted_client_key(request: Request) -> str:
    forwarded_for = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
    if forwarded_for:
        return forwarded_for
    if request.client is not None:
        return request.client.host
    return "unknown"


def create_app(
    output_dir: Path | None = None,
    *,
    hosted_demo: bool = False,
    discovery_provider: DiscoveryProvider | None = None,
    hosted_runs_enabled: bool | None = None,
    hosted_run_limit: int = HOSTED_RUN_LIMIT,
    hosted_run_window_seconds: float = HOSTED_RUN_WINDOW_SECONDS,
    hosted_global_run_limit: int = HOSTED_GLOBAL_RUN_LIMIT,
    hosted_max_concurrent: int = HOSTED_MAX_CONCURRENT_RUNS,
    hosted_max_tracked_clients: int = HOSTED_MAX_TRACKED_CLIENTS,
    research_evidence_provider: ResearchEvidenceProvider | None = None,
    catalog_loader: Callable[[], PlaceCatalog] = load_catalog,
    hosted_mcp: Starlette | None = None,
) -> FastAPI:
    """Create the loopback-only browser application.

    ``hosted_mcp`` (public site only) serves the hosted MCP and its authorization server
    beside the pages; its lifespan runs inside this app's.
    """
    if hosted_mcp is not None and not hosted_demo:
        raise ValueError("hosted_mcp is served only by the hosted site (hosted_demo=True)")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if hosted_mcp is None:
            yield
            return
        async with hosted_mcp.router.lifespan_context(hosted_mcp):
            yield

    app = FastAPI(
        title="Lifescape",
        docs_url=None,
        redoc_url=None,
        openapi_url=None if hosted_demo else "/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(BodyLimitMiddleware)
    allowed_hosts = ["127.0.0.1", "localhost", "[::1]"]
    if hosted_demo:
        allowed_hosts.extend(["lifescape.buildproven.ai", "*.vercel.app"])
        # Inside the host check, so the owner app never answers a request for another host.
        app.add_middleware(HostedStaticBoundaryMiddleware, owner_app=hosted_mcp)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=allowed_hosts,
    )
    package_dir = Path(__file__).resolve().parent
    template_environment = Environment(
        loader=FileSystemLoader(package_dir / "templates"),
        autoescape=select_autoescape(("html",)),
    )
    landing_template = template_environment.get_template("landing.html")
    demo_template = template_environment.get_template("demo.html")
    app_template = template_environment.get_template("app.html")
    privacy_template = template_environment.get_template("privacy.html")
    terms_template = template_environment.get_template("terms.html")
    app.mount("/static", StaticFiles(directory=package_dir / "static"), name="static")
    root_output = (output_dir or Path("outputs/app")).resolve()
    run_directories: dict[str, Path] = {}
    imported_evidence: OrderedDict[str, str] = OrderedDict()
    workspace = ResearchWorkspace(root_output / "research-workspace")
    research_packets: OrderedDict[str, ResearchPacket] = OrderedDict()
    promoted_evidence: dict[str, list[PromotionResult]] = {}
    research_reviews: dict[str, list[ReviewRecord]] = {}
    fetched_evidence: dict[str, EvidenceFetchResult] = {}
    fetch_history: dict[str, list[FetchSnapshot]] = {}
    for stored in workspace.load():
        packet = stored.packet
        research_packets[packet.id] = packet
        promoted_evidence[packet.id] = list(stored.promotions)
        research_reviews[packet.id] = list(stored.reviews)
        fetch_history[packet.id] = list(stored.fetch_history)
        fetched_evidence[packet.id] = (
            fetch_history[packet.id][-1].result
            if fetch_history[packet.id]
            else EvidenceFetchResult()
        )

    def stored_research_packet(packet: ResearchPacket) -> StoredResearchPacket:
        return StoredResearchPacket(
            packet=packet,
            promotions=tuple(promoted_evidence.get(packet.id, ())),
            reviews=tuple(research_reviews.get(packet.id, ())),
            fetch_history=tuple(fetch_history.get(packet.id, ())),
        )

    def restore_research_packet(stored: StoredResearchPacket | None, packet_id: str) -> None:
        if stored is None:
            research_packets.pop(packet_id, None)
            promoted_evidence.pop(packet_id, None)
            research_reviews.pop(packet_id, None)
            fetched_evidence.pop(packet_id, None)
            fetch_history.pop(packet_id, None)
            return
        research_packets[packet_id] = stored.packet
        promoted_evidence[packet_id] = list(stored.promotions)
        research_reviews[packet_id] = list(stored.reviews)
        fetch_history[packet_id] = list(stored.fetch_history)
        fetched_evidence[packet_id] = (
            stored.fetch_history[-1].result if stored.fetch_history else EvidenceFetchResult()
        )

    def save_research_packet(packet: ResearchPacket, before: StoredResearchPacket | None) -> None:
        try:
            workspace.save(stored_research_packet(packet))
        except OSError as exc:
            restore_research_packet(before, packet.id)
            raise ResearchError(f"cannot save local research workspace: {exc}") from exc

    discovery: DiscoveryService | None = None
    catalog_error: str | None = None
    catalog_load_seconds = 0.0
    if not hosted_demo:
        started = time.perf_counter()
        try:
            discovery = DiscoveryService(catalog_loader())
        except CatalogUnavailableError as exc:
            catalog_error = f"CATALOG_UNAVAILABLE: {exc}"
        catalog_load_seconds = round(time.perf_counter() - started, 3)
    app.state.catalog_load_seconds = catalog_load_seconds

    def require_discovery() -> DiscoveryService:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        if discovery is None:
            raise HTTPException(status_code=503, detail=catalog_error)
        return discovery

    evidence_provider = research_evidence_provider or ConnectorEvidenceProvider.from_environment()
    hosted_guard = HostedRunGuard(
        enabled=(not hosted_demo if hosted_runs_enabled is None else hosted_runs_enabled),
        run_limit=hosted_run_limit,
        window_seconds=hosted_run_window_seconds,
        global_run_limit=hosted_global_run_limit,
        max_concurrent=hosted_max_concurrent,
        max_tracked_clients=hosted_max_tracked_clients,
    )

    @app.get("/", include_in_schema=False)
    def index() -> HTMLResponse:
        if hosted_demo:
            return HTMLResponse(landing_template.render(page=PUBLIC_PAGES["/"]))
        return HTMLResponse(
            app_template.render(
                rail_note_title="Local by design",
                rail_note_body="Your evidence and outputs stay on this computer.",
            )
        )

    @app.get("/demo", include_in_schema=False)
    def finished_demo() -> Response:
        if not hosted_demo:
            return RedirectResponse("/")
        return HTMLResponse(demo_template.render(page=PUBLIC_PAGES["/demo"]))

    @app.get("/privacy", include_in_schema=False)
    def privacy_policy() -> HTMLResponse:
        """The hosted server's privacy policy, which the plugin manifest names (BUI-2021)."""
        if not hosted_demo:
            raise HTTPException(status_code=404, detail="the local app has no hosted privacy page")
        return HTMLResponse(privacy_template.render(page=PUBLIC_PAGES["/privacy"]))

    @app.get("/terms", include_in_schema=False)
    def terms_of_use() -> HTMLResponse:
        """The hosted server's terms of use, linked from every public page."""
        if not hosted_demo:
            raise HTTPException(status_code=404, detail="the local app has no hosted terms page")
        return HTMLResponse(terms_template.render(page=PUBLIC_PAGES["/terms"]))

    site_dir = package_dir / "static" / "site"

    def serve_site_file(name: str, media_type: str) -> Callable[[], FileResponse]:
        def site_file() -> FileResponse:
            return FileResponse(site_dir / name, media_type=media_type)

        return site_file

    # Browsers and home screens ask for these at the site root, not under /static.
    for name, media_type in SITE_ROOT_FILES.items():
        app.add_api_route(
            f"/{name}", serve_site_file(name, media_type), methods=["GET"], include_in_schema=False
        )

    @app.get("/api/bootstrap")
    def bootstrap() -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        with bundled_benchmark() as (evidence_path, config_dir):
            metric_definitions = load_metrics(config_dir)
            metric_ids = tuple(metric.id for metric in metric_definitions)
            fieldnames, rows = _read_evidence(evidence_path.read_text(encoding="utf-8"), metric_ids)
            profile = yaml.safe_load(
                (config_dir / "user_profile.example.yaml").read_text(encoding="utf-8")
            )
        return {
            "mode": "hosted-demo" if hosted_demo else "synthetic-demo",
            "allow_imports": not hosted_demo,
            "persistent_outputs": not hosted_demo,
            "places": _catalog(rows, metric_ids),
            "metric_count": len(metric_ids),
            "metrics": list(metric_ids),
            "metric_details": [
                {"id": metric.id, "name": metric.name, "critical": metric.critical}
                for metric in metric_definitions
            ],
            "defaults": {
                "purchase_budget_max": profile["purchase_budget_max"],
                "future_self_age": profile["future_self_ages"][1],
                "household": "couple",
            },
            "field_count": len(fieldnames),
            "discovery": _discovery_summary(discovery, catalog_error),
        }

    @app.get("/api/places")
    def lookup_places(
        query: Annotated[str, Query(min_length=2, max_length=120)],
        limit: Annotated[int, Query(ge=1, le=20)] = 10,
    ) -> dict[str, object]:
        service = require_discovery()
        return {
            "places": [
                {
                    "place_id": place.place_id,
                    "name": place.name,
                    "state": place.state,
                    "label": place.label,
                    "population": place.population,
                    "serving_eligible": place.serving_eligible,
                    "values": place.values,
                }
                for place in service.catalog.lookup(query, limit)
            ]
        }

    @app.post("/api/place-recommendations")
    async def recommend_places(request: Request) -> dict[str, Any]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request, require_origin=True)
        service = require_discovery()
        try:
            profile = SearchProfile.model_validate_json(await request.body())
        except ValidationError as exc:
            raise RequestValidationError(
                [
                    {**error, "loc": ("body", *error["loc"])}
                    for error in exc.errors(include_url=False, include_context=False)
                ]
            ) from exc
        try:
            return service.search(profile, limit=DEFAULT_RECOMMENDATION_LIMIT)
        except DiscoveryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/evidence/inspect")
    async def inspect_evidence(request: Request) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request, trust_forwarded_proto=hosted_demo)
        try:
            raw_evidence = await request.body()
            if not raw_evidence:
                raise ValueError("evidence CSV is empty")
            csv_text = raw_evidence.decode("utf-8")
            with bundled_config() as config_dir:
                metric_ids = tuple(metric.id for metric in load_metrics(config_dir))
            _, rows = _read_evidence(csv_text, metric_ids)
            evidence_token = uuid4().hex[:12]
            imported_evidence[evidence_token] = csv_text
            while len(imported_evidence) > 8:
                imported_evidence.popitem(last=False)
            return {
                "places": _catalog(rows, metric_ids),
                "metric_count": len(metric_ids),
                "evidence_kind": _evidence_kind(rows),
                "evidence_token": evidence_token,
            }
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def research_response(packet: ResearchPacket) -> dict[str, object]:
        with bundled_config() as config_dir:
            metrics = load_metrics(config_dir)
        promotions = tuple(promoted_evidence.get(packet.id, ()))
        reviews = tuple(research_reviews.get(packet.id, ()))
        fetched = fetched_evidence.get(packet.id, EvidenceFetchResult())
        needs = readiness_for(packet, metrics, promotions)
        promoted_keys = {
            (item.observation.place.place_id, item.observation.metric_id) for item in promotions
        }
        rejected_keys = {
            (item.place_id, item.metric_id)
            for item in reviews
            if item.decision is ReviewDecision.REJECTED
        }
        fetched_by_key = {
            (item.place.place_id, item.metric_id): item for item in fetched.observations
        }
        statuses: dict[str, dict[str, str]] = {}
        for lead in packet.leads:
            lead_status: dict[str, str] = {}
            for metric in metrics:
                key = (lead.place.place_id, metric.id)
                if key in rejected_keys:
                    lead_status[metric.id] = "rejected"
                elif key in promoted_keys:
                    lead_status[metric.id] = "approved"
                elif key in fetched_by_key:
                    lead_status[metric.id] = "awaiting_review"
                elif metric.finalist_only:
                    lead_status[metric.id] = "finalist_verification"
                else:
                    lead_status[metric.id] = "not_fetched"
            statuses[lead.place.place_id] = lead_status
        return {
            "packet_id": packet.id,
            "state": state_for(packet, metrics, promotions),
            "discovery_provider": packet.discovery_provider,
            "brief": packet.brief.model_dump(mode="json"),
            "leads": [
                {
                    "place_id": lead.place.place_id,
                    "name": lead.place.name,
                    "state": lead.place.state,
                    "rationale": lead.rationale,
                    "caveats": list(lead.caveats),
                    "discovery_urls": [str(url) for url in lead.discovery_urls],
                    "connector_geographies": dict(lead.connector_geographies),
                    "research_state": lead.state,
                    "unresolved_critical_metrics": list(needs[lead.place.place_id]),
                }
                for lead in packet.leads
            ],
            "reviews": [item.model_dump(mode="json") for item in reviews],
            "evidence": [item.model_dump(mode="json") for item in fetched.observations],
            "fetch_history_count": len(fetch_history.get(packet.id, ())),
            "fetch_history": [
                snapshot.model_dump(mode="json") for snapshot in fetch_history.get(packet.id, ())
            ],
            "evidence_status": statuses,
            "fetch_errors": {place_id: list(errors) for place_id, errors in fetched.errors.items()},
            "disclosure": (
                "Discovery leads are not verified evidence and cannot affect gates or ranking. "
                "Public-source adapters may fetch candidate observations, but a human must "
                "approve an eligible record before a decision run."
            ),
        }

    @app.post("/api/research/discover")
    def discover_candidates(brief: SearchBrief, request: Request) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request)
        try:
            provider = discovery_provider or ClaudeDiscoveryProvider.from_environment()
            packet = create_packet(
                brief,
                provider.discover(brief),
                discovery_provider=getattr(provider, "provenance_label", type(provider).__name__),
            )
            research_packets[packet.id] = packet
            promoted_evidence[packet.id] = []
            research_reviews[packet.id] = []
            fetch_history[packet.id] = []
            save_research_packet(packet, None)
            while len(research_packets) > 8:
                expired_id, _ = research_packets.popitem(last=False)
                promoted_evidence.pop(expired_id, None)
                research_reviews.pop(expired_id, None)
                fetched_evidence.pop(expired_id, None)
                fetch_history.pop(expired_id, None)
            return research_response(packet)
        except ResearchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/research/select")
    def select_research_leads(
        payload: ResearchSelectionRequest, request: Request
    ) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request)
        try:
            packet = research_packets[payload.packet_id]
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="research packet is not available in this session"
            ) from exc
        try:
            selected = select_packet_leads(payload, packet=packet)
            before = None
            research_packets[selected.id] = selected
            promoted_evidence[selected.id] = []
            research_reviews[selected.id] = []
            fetched_evidence[selected.id] = EvidenceFetchResult()
            fetch_history[selected.id] = []
            save_research_packet(selected, before)
        except ResearchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return research_response(selected)

    @app.post("/api/research/fetch")
    def fetch_research_evidence(
        payload: ResearchSelectionRequest, request: Request
    ) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request)
        try:
            packet = research_packets[payload.packet_id]
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="research packet is not available in this session"
            ) from exc
        if set(payload.place_ids) != {lead.place.place_id for lead in packet.leads}:
            raise HTTPException(
                status_code=422,
                detail="fetch request must include every selected packet candidate exactly once",
            )
        try:
            before = stored_research_packet(packet)
            fetched = evidence_provider.fetch(packet)
            fetched_evidence[packet.id] = fetched
            fetch_history.setdefault(packet.id, []).append(workspace.snapshot(fetched))
            save_research_packet(packet, before)
        except (ResearchError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return research_response(packet)

    @app.get("/api/research/packets/{packet_id}")
    def inspect_research_packet(packet_id: str) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        try:
            return research_response(research_packets[packet_id])
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="research packet is not available in this session"
            ) from exc

    @app.post("/api/research/promote")
    def promote_research_evidence(payload: PromotionRequest, request: Request) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request)
        try:
            packet = research_packets[payload.packet_id]
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="research packet is not available in this session"
            ) from exc
        try:
            before = stored_research_packet(packet)
            with bundled_config() as config_dir:
                existing = {
                    (item.observation.place.place_id, item.observation.metric_id)
                    for item in promoted_evidence.get(packet.id, ())
                }
                if (payload.place.place_id, payload.metric_id) in existing:
                    raise ResearchError(
                        "that observation has already been approved for this packet"
                    )
                rejected = {
                    (item.place_id, item.metric_id)
                    for item in research_reviews.get(packet.id, ())
                    if item.decision is ReviewDecision.REJECTED
                }
                if (payload.place.place_id, payload.metric_id) in rejected:
                    raise ResearchError(
                        "that observation has already been rejected for this packet"
                    )
                result = promote_evidence(
                    payload,
                    packet=packet,
                    metrics=load_metrics(config_dir),
                    sources=load_sources(config_dir),
                )
            promoted_evidence.setdefault(packet.id, []).append(result)
            research_reviews.setdefault(packet.id, []).append(
                ReviewRecord(
                    packet_id=result.packet_id,
                    place_id=result.observation.place.place_id,
                    metric_id=result.observation.metric_id,
                    reviewer=result.reviewer,
                    decision=ReviewDecision.APPROVED,
                )
            )
            save_research_packet(packet, before)
            return research_response(packet)
        except ResearchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/research/approve-fetched")
    def approve_fetched_research_evidence(
        payload: FetchedPromotionRequest, request: Request
    ) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request)
        try:
            packet = research_packets[payload.packet_id]
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="research packet is not available in this session"
            ) from exc
        fetched = fetched_evidence.get(packet.id, EvidenceFetchResult())
        observation = next(
            (
                item
                for item in fetched.observations
                if item.place.place_id == payload.place_id and item.metric_id == payload.metric_id
            ),
            None,
        )
        if observation is None:
            raise HTTPException(
                status_code=422,
                detail="that fetched observation is not available for this packet",
            )
        try:
            before = stored_research_packet(packet)
            with bundled_config() as config_dir:
                existing = {
                    (item.observation.place.place_id, item.observation.metric_id)
                    for item in promoted_evidence.get(packet.id, ())
                }
                if (payload.place_id, payload.metric_id) in existing:
                    raise ResearchError(
                        "that observation has already been approved for this packet"
                    )
                rejected = {
                    (item.place_id, item.metric_id)
                    for item in research_reviews.get(packet.id, ())
                    if item.decision is ReviewDecision.REJECTED
                }
                if (payload.place_id, payload.metric_id) in rejected:
                    raise ResearchError(
                        "that observation has already been rejected for this packet"
                    )
                result = promote_fetched_evidence(
                    payload,
                    packet=packet,
                    observation=observation,
                    metrics=load_metrics(config_dir),
                    sources=load_sources(config_dir),
                )
            promoted_evidence.setdefault(packet.id, []).append(result)
            research_reviews.setdefault(packet.id, []).append(
                ReviewRecord(
                    packet_id=packet.id,
                    place_id=payload.place_id,
                    metric_id=payload.metric_id,
                    reviewer=result.reviewer,
                    decision=ReviewDecision.APPROVED,
                )
            )
            save_research_packet(packet, before)
            return research_response(packet)
        except ResearchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/research/reject")
    def reject_research_evidence(payload: RejectionRequest, request: Request) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(request)
        try:
            packet = research_packets[payload.packet_id]
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="research packet is not available in this session"
            ) from exc
        try:
            before = stored_research_packet(packet)
            existing = {
                (item.place_id, item.metric_id)
                for item in research_reviews.get(packet.id, ())
                if item.decision is ReviewDecision.REJECTED
            }
            if (payload.place.place_id, payload.metric_id) in existing:
                raise ResearchError("that observation has already been rejected for this packet")
            approved = {
                (item.observation.place.place_id, item.observation.metric_id)
                for item in promoted_evidence.get(packet.id, ())
            }
            if (payload.place.place_id, payload.metric_id) in approved:
                raise ResearchError("that observation has already been approved for this packet")
            with bundled_config() as config_dir:
                result = reject_evidence(payload, packet=packet, metrics=load_metrics(config_dir))
            research_reviews.setdefault(packet.id, []).append(result)
            save_research_packet(packet, before)
            return {"review": result.model_dump(mode="json"), "packet": research_response(packet)}
        except ResearchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def export_complete_packet(
        packet_id: str,
        suffix: str,
        render: Callable[[tuple[PromotionResult, ...], tuple[MetricDefinition, ...]], str],
    ) -> Response:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        try:
            packet = research_packets[packet_id]
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="research packet is not available in this session"
            ) from exc
        with bundled_config() as config_dir:
            metrics = load_metrics(config_dir)
            promotions = tuple(promoted_evidence.get(packet.id, ()))
            try:
                require_complete_packet_evidence(packet, metrics, promotions)
                csv_text = render(promotions, metrics)
            except ResearchError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(
            csv_text,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{packet.id}-{suffix}"'},
        )

    @app.get("/api/research/packets/{packet_id}/evidence.csv")
    def export_research_evidence(packet_id: str) -> Response:
        return export_complete_packet(packet_id, "approved-evidence.csv", export_approved_evidence)

    @app.get("/api/research/packets/{packet_id}/manifest.csv")
    def export_research_manifest(packet_id: str) -> Response:
        """The per-metric provenance manifest that ``audit-evidence --manifest`` needs."""
        return export_complete_packet(
            packet_id,
            "approved-manifest.csv",
            lambda promotions, _metrics: export_approved_manifest(promotions),
        )

    @app.post("/api/run")
    def run_comparison(payload: AppRunRequest, request: Request) -> dict[str, object]:
        if hosted_demo:
            raise HTTPException(status_code=404, detail="the hosted site has no application API")
        _validate_mutation_origin(
            request,
            trust_forwarded_proto=hosted_demo,
            require_origin=hosted_demo,
        )
        guarded_run = False
        if hosted_demo:
            hosted_guard.acquire(_hosted_client_key(request))
            guarded_run = True
        token = uuid4().hex[:12]
        runs_root = root_output / "runs"
        run_dir = runs_root / token
        try:
            if len(payload.selected_place_ids) < 2:
                raise ValueError("select at least two towns before running a comparison")
            runs_root.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".staging-", dir=runs_root) as staging_name:
                staging_dir = Path(staging_name)
                with bundled_benchmark() as (benchmark_evidence, benchmark_config):
                    metric_ids = tuple(metric.id for metric in load_metrics(benchmark_config))
                    csv_text = benchmark_evidence.read_text(encoding="utf-8")
                    research_packet = None
                    if payload.research_packet_id is not None:
                        try:
                            research_packet = research_packets[payload.research_packet_id]
                        except KeyError as exc:
                            raise ValueError(
                                "research packet is not available in this session"
                            ) from exc
                        selected = set(payload.selected_place_ids)
                        packet_places = {lead.place.place_id for lead in research_packet.leads}
                        if selected != packet_places:
                            raise ValueError(
                                "a research run must include every packet candidate exactly once"
                            )
                        promotions = tuple(promoted_evidence.get(research_packet.id, ()))
                        require_complete_packet_evidence(
                            research_packet, load_metrics(benchmark_config), promotions
                        )
                        csv_text = export_approved_evidence(
                            promotions, load_metrics(benchmark_config)
                        )
                    elif payload.evidence_token is not None:
                        try:
                            csv_text = imported_evidence[payload.evidence_token]
                        except KeyError as exc:
                            raise ValueError(
                                "imported evidence is no longer available; import it again"
                            ) from exc
                    fieldnames, rows = _read_evidence(csv_text, metric_ids)
                    evidence_path = staging_dir / "evidence.csv"
                    _filter_evidence(
                        fieldnames, rows, set(payload.selected_place_ids), evidence_path
                    )
                    config_dir = benchmark_config
                    if payload.evidence_token is not None or research_packet is not None:
                        config_dir = staging_dir / "config"
                        shutil.copytree(benchmark_config, config_dir)
                        brief_path = config_dir / "research_brief.yaml"
                        brief = yaml.safe_load(brief_path.read_text(encoding="utf-8"))
                        brief["benchmark_only"] = False
                        brief_path.write_text(
                            yaml.safe_dump(brief, sort_keys=False), encoding="utf-8"
                        )
                    profile_path = staging_dir / "profile.yaml"
                    _prepare_profile(
                        config_dir / "user_profile.example.yaml",
                        profile_path,
                        budget=payload.purchase_budget_max,
                        age=payload.future_self_age,
                        household=payload.household,
                    )
                    result = execute_run(
                        evidence_path=evidence_path,
                        config_dir=config_dir,
                        profile_path=profile_path,
                        database_path=staging_dir / "lifescape.sqlite",
                        output_dir=staging_dir,
                    )
                response = _response(result, token, downloads_enabled=not hosted_demo)
                if hosted_demo:
                    return response
                staging_dir.replace(run_dir)
            run_directories[token] = run_dir
            return response
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            if guarded_run:
                hosted_guard.release()

    @app.get("/api/downloads/{token}/{filename}")
    def download(
        token: Annotated[str, ApiPath(pattern=r"^[a-f0-9]{12}$")],
        filename: Annotated[str, ApiPath()],
    ) -> FileResponse:
        if hosted_demo:
            raise HTTPException(
                status_code=404,
                detail="downloads are available only in the local app",
            )
        if filename not in DOWNLOAD_FILES:
            raise HTTPException(status_code=404, detail="unknown report")
        run_dir = run_directories.get(token)
        if run_dir is None:
            raise HTTPException(status_code=404, detail="run is not available in this session")
        path = run_dir / filename
        if not path.is_file():
            raise HTTPException(status_code=404, detail="report was not generated")
        return FileResponse(path, filename=filename)

    return app


def create_hosted_site(output_dir: Path, env: Mapping[str, str] | None = None) -> FastAPI:
    """The public site: the landing and demo pages, and the hosted MCP at ``/api/mcp``.

    ``env`` (default: the process environment) holds the OAuth and store settings
    (``lifescape.mcp_http.create_hosted_mcp_app``); without them the pages still serve.
    """
    settings = os.environ if env is None else env
    owner = create_hosted_mcp_app(output_dir=output_dir / "mcp", env=settings)
    return create_app(output_dir, hosted_demo=True, hosted_mcp=owner)


def serve(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    output_dir: Path | None = None,
    open_browser: bool = True,
) -> None:
    """Launch the local app and optionally open its browser tab."""
    url = f"http://{host}:{port}"
    if open_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    uvicorn.run(create_app(output_dir), host=host, port=port, log_level="warning")
