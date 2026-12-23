# Architecture

Lifescape has two layers with a one-way boundary: a **discovery layer** that finds and explains
candidate towns, and an **evidence layer** that decides. Discovery output never flows into the
evidence layer except as a user's choice of which towns to verify.

```text
                    advisory                          authoritative
  ┌──────────────────────────────────────┐   ┌─────────────────────────────────────┐
  │ Census catalog ─▶ DiscoveryService   │   │ reviewed CSV ─▶ execute_run         │
  │ (hash-verified)    search(profile)   │   │ gates → scoring → sensitivity → DB  │
  │        │                │            │   │            │                        │
  │   /api/places   /api/place-          │   │       /api/run, reports             │
  │                 recommendations      │   │            ▲                        │
  └────────┬─────────────────┬───────────┘   └────────────┼────────────────────────┘
           ▼                 ▼                            │
      browser: Preferences → Boundaries → Matches → Shortlist ─▶ Verify (choose towns)
               (scenario saved only in this browser's localStorage)
```

- `discovery.py` owns profile validation, catalog integrity, normalization, similarity, ranking,
  explanations, and diagnostics (ADR-place-discovery-contract). It imports nothing from
  `pipeline`, `evidence`, `gates`, `scoring`, `sensitivity`, `db`, or `reports`; a test enforces
  this.
- `scripts/build_place_catalog.py` builds the packaged catalog reproducibly from pinned official
  Census files and writes the manifest (source hashes, field definitions, coverage, bounds).
- `web.py` loads the catalog once at `create_app`, serves the two discovery routes, and keeps the
  evidence routes unchanged. A catalog failure degrades discovery only (`503 CATALOG_UNAVAILABLE`).
- `static/scenario.js` validates, migrates, and backs up the saved search; `static/app.js` renders
  the journey and calls `/api/run` only with towns that have reviewed evidence.

## Evidence engine

The engine is a deterministic local pipeline:

```text
frozen YAML + manual CSV
          │
          ▼
strict config and evidence validation
          │
          ├── rejected source/geography/freshness → typed error
          ▼
SQLite provenance → hard gates → eligible set → normalization/scoring
                                             │
                                             ├── seeded sensitivity
                                             └── Markdown/CSV reports
```

Configuration is immutable after validation. The run ID hashes canonical configuration and evidence content. Gates execute before ranking. The reporting path consumes the same evaluated domain records that are persisted, so it cannot silently reinterpret evidence.

The supported version-one interface ends at the reviewed CSV boundary. The connector protocol
under `src/lifescape/connectors`, ACS/NOAA adapters, and research-packet workflow are experimental;
their fetched observations remain review-pending until a human approves them.

## MCP agent surface

`lifescape mcp` serves the discovery and evidence engines to an agent over stdio
(`src/lifescape/mcp_server.py::create_server`). The tools call the same engines as the local app
and keep their rules: preferences discover, gates eliminate, weights rank, evidence decides.

- Every tool takes a strict input schema; an unknown or missing argument is a tool error (PRD FR17).
- `find_place` and `discover_towns` return Tier C discovery leads and never affect a gate or score
  (PRD FR18).
- Each `discover_towns` match and each `profile.exemplars` entry carries `latitude` and
  `longitude`, the place's Census internal point from the packaged catalog, or `null` when the
  catalog has none (PRD FR18). Claude draws a requested map in chat from these fields; no tile
  service is called, so the profile does not leave the conversation.
- `compare_finalists` is the only ranking tool. A finalist with failed or unknown critical evidence
  is blocked and unranked (PRD FR19).
- `explain_town` returns the research card bucket and the next action for each unresolved critical
  metric (PRD FR20).
- `run_tool` is the one stable door (PRD FR21): Claude keeps a connector's tool list from the start of
  a chat, so a tool added later is missing from an open chat. With no arguments it lists every tool;
  with a name it validates the arguments against that tool's current schema and calls it. The
  server instructions tell the agent to call it first and never to ask for a new chat.

### Usage counts

The hosted server counts how much each tool is used, so the build system has a real-use signal
(BUI-2376, `src/lifescape/usage.py`). Each finished tool call adds 1 to a row keyed by UTC day,
tool name and outcome (`ok` or `error`) in the hosted database (`tool_call_counts`, on
`DatabaseStore`). The row holds nothing else: no user ID, arguments or results. A `run_tool` call
counts under the tool it ran; a tool name the server does not have is never stored. The stdio
server counts nothing.

- `GET /api/usage` returns the last 30 days as JSON (`{"from", "to", "days": {day: {tool: {"ok",
  "error"}}}}`) to `Authorization: Bearer <USAGE_TOKEN>` only. Without the token, and always while
  `USAGE_TOKEN` is unset, it answers 401.
- A failure to count never fails the tool call. The first failure in a process is logged; later
  ones are not, so a store that is down does not flood the log.
- The per-user daily-limit counts (`daily_tool_calls`) keep the current UTC day only. A call
  drops the past days' rows, and so does Vercel's daily cron, `GET /api/cron/daily-calls`
  (`src/lifescape/cron.py`, BUI-2775), so a quiet site keeps no user's login after their day. It
  needs `Authorization: Bearer <CRON_SECRET>`; without it, and always while `CRON_SECRET` is
  unset, it answers 401.

### Hosted sign-in (OAuth)

The hosted endpoint (`src/lifescape/mcp_http.py`) is its own OAuth 2.1 authorization server
(`src/lifescape/oauth.py`); sign-in is delegated to GitHub. A client gets a client ID in one of
two ways:

- **Client ID Metadata Document (CIMD, BUI-2361).** The server metadata advertises
  `client_id_metadata_document_supported: true` and the `none` token auth method, so claude.ai
  uses CIMD (MCP 2026-07-28 client registration). The client ID is an `https` URL with a path on a
  host name (not an IP address, `localhost`, or a single label). `/authorize` fetches it (HTTPS
  only, every redirect too, at most 3 redirects, 5 s in total, 64 KB at most). Each fetch resolves
  the host, refuses it unless every address is public (not private, loopback, link-local, shared
  or multicast), and connects to the checked address with TLS verified against the host name, so
  DNS rebinding cannot reach this network. It requires the document's `client_id` to equal the URL, a
  `client_name`, `redirect_uris`, and the `none` auth method, and accepts only a `redirect_uri`
  the document lists exactly (a loopback callback matches whatever its port). The document cannot
  widen the redirects `/register` allows (Claude's, ChatGPT's, loopback). A refusal is an HTML
  page with `invalid_client` or `invalid_request`, never a redirect. `/token` treats the URL as
  a public client: the signed code or refresh token, bound to that client ID, and PKCE S256
  prove it, so the document is not fetched again.
- **Issuer identification (RFC 9207, BUI-2556).** The server metadata sets
  `authorization_response_iss_parameter_supported: true`, and every redirect that answers an
  authorization request (the code redirect and the error redirect to the client) carries `iss`
  equal to the metadata `issuer`. ChatGPT uses its stable redirect
  `https://chatgpt.com/connector_platform_oauth_redirect` only when the server sets this flag.
- **Dynamic Client Registration** at `/register` (RFC 7591), deprecated by MCP 2026-07-28 and
  kept for the deprecation window (at least 12 months). The client ID is the signed registration.

## Experimental AI-assisted discovery boundary

The retained experimental API may send a `SearchBrief` to an opt-in discovery provider and
receive a session-local `ResearchPacket`. The packet contains candidate leads,
rationales, caveats, and optional discovery links only. It is not an evidence CSV or
an engine input.

```text
SearchBrief → optional Claude discovery → ResearchPacket (Tier C)
                                              │
                          selected leads → ACS/NOAA adapter fetch
                                              │
                              human-reviewed A/B source record
                                              ▼
                                      promotion validation
                                              │
                                      normal evidence CSV
                                              │
                                              ▼
                                      execute_run (only when complete)
```

`execute_run` remains the only authority for gates, scoring, sensitivity, persistence,
and reports. A promotion validates one source record without changing any current run.
Tier C material, incomplete provenance, and geography mismatches fail before a record
can become an `ObservationRecord`.
