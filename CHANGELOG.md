# Changelog

## Unreleased

### Added

- **Skills over MCP.** The MCP server serves the plugin's skill through the Skills extension
  (`io.modelcontextprotocol/skills`), so a client sees `lifescape:lifescape` without installing the
  plugin. It serves the same `skills/lifescape/SKILL.md` file the plugin ships.
- **Plugin evals.** `evals/` holds a six-case `claude plugin eval` suite with a mocked server, and a
  manual-only **Plugin evals** workflow.
- **Review and PR tending rules.** `REVIEW.md` tunes `/code-review` to evidence approval, critical
  gates, public-data sourcing, and data deletion. `.claude/skills/steward/SKILL.md` tells `/ship`
  and PR Steward how to test, what to leave alone, and never to merge.

### Fixed

- **Match card hospital note names how the facility was located (BUI-2453).** The note said every
  distance went to the facility's ZIP Code centroid. It now says the facility's street address
  (Census Geocoder) or, when the geocoder could not match the address, the centroid of its ZIP
  Code Tabulation Area. A snapshot saved before the location method existed says the method is
  not recorded.
- **Catalog rebuild fetches the pinned CMS hospital file again (BUI-2429).** CMS removed the
  pinned `Hospital_General_Information.csv` URL (HTTP 404), so a clean rebuild stopped.
  `scripts/build_place_catalog.py` now fetches the same file from its Internet Archive copy when
  the pinned URL fails; its bytes match the SHA-256 the manifest pins, and the manifest still
  records the CMS URL. Every cached or downloaded input must now match the SHA-256 the manifest
  records for its URL; a mismatch or a failed fetch stops the build and names the URL, the cache
  file, each source's error, and both digests.

## 1.2.0 — 2026-11-21

Lifescape is finished and free for everyone under the MIT License, with no paid tier. The README
now leads with the free local install: download `lifescape.mcpb` and `lifescape-skill.zip` from the
latest GitHub release and install them in Claude Desktop, or run the local web app and CLI with
`uvx` (BUI-2072).

### Added

- **Local MCP server (BUI-1779).** `lifescape mcp` serves the discovery and evidence tools over
  stdio, and `make mcpb` builds the Claude Desktop extension and skill ZIP from a checkout with a
  pinned `@anthropic-ai/mcpb` (BUI-2019, BUI-2020).

- **Hosted MCP at `/api/mcp` (BUI-1901, BUI-1903, BUI-1904, BUI-2010, BUI-2027).**
  `lifescape.buildproven.ai/api/mcp` serves the same tools over Streamable HTTP. Claude signs in
  through GitHub OAuth, and only the GitHub login in `OWNER_GITHUB_LOGIN` gets a token. Discovery
  and evidence are stored in Postgres, and spent OAuth codes and refresh tokens are shared across
  instances. It is the author's own instance; the README's deploy section says how to run your
  own.

- **Claude plugin (BUI-1905).** The repository root is a Claude plugin: `.claude-plugin/plugin.json`
  names it, `.mcp.json` points at the hosted server, and `skills/lifescape` is the skill.

- **Evidence from a research packet (BUI-2018, BUI-2031).** `compare_finalists`, `explain_town`,
  and `inspect_evidence` take `packet_id`, a research packet whose approved values they export, as
  the one evidence input in place of `evidence_path`. The hosted server accepts only `packet_id`.
  `inspect_evidence` shows a packet's open critical values.

- **Report text export (BUI-2022).** `export_report` returns the Markdown and CSV report text kept
  in the store, so the hosted server returns it from any instance.

- **NOAA station geographies (BUI-2016).** `fetch_live_evidence` reads the NOAA station-year for
  each place ID from `LIFESCAPE_RESEARCH_GEOGRAPHIES`.

- **Privacy page (BUI-2021).** The hosted site serves `/privacy`, which states what the hosted
  server stores, who can sign in, and how to delete the data. The plugin manifest names it as
  `privacyPolicyUrl`.

- **Hospital provenance says how the hospital was located (BUI-1491).** Each place's
  `hospital_source` now carries a location method: `census_geocoder` (street address matched by
  the Census Geocoder) or `zcta_centroid` (ZIP Code Tabulation Area centroid), so a user can see
  how precise the hospital distance is. Discovery results show it as
  `hospital_source.location_method`, and discovery refuses to load a catalog whose
  `hospital_source` has any other method or none. The catalog was rebuilt from the same pinned inputs as catalog
  `us-places-acs2024-noaa1991-2020-character-hospital-v6`; no distance or other value changed
  (26,862 places use a geocoded hospital, 5,179 a ZCTA centroid).

- **Reject a fetched value from chat (BUI-2017).** The MCP `reject_evidence` tool records the
  named owner's rejection of one fetched value, with a reason, in its research packet.
  `approve_evidence` then refuses that value. A reason that is only spaces, or under eight
  characters after spaces are removed, is now refused.

- **Product tour video.** The public landing page shows a 40-second recorded walkthrough of the
  local app (`static/tour.mp4`), with a poster and a text list of the steps.

### Fixed

- **Catalog rebuild reads a committed Census geocoder response (BUI-1722).**
  `scripts/build_place_catalog.py` now reads the hospital geocoder results from
  `data/place-catalog/census-geocoder-response.csv` and calls Census only with
  `--refresh-geocoder`. `--verify` runs offline, fails when the committed response's SHA-256 is
  not the one in the manifest (naming both), and requires the rebuilt catalog and manifest to
  match byte for byte. The earlier response was not kept, so the catalog was rebuilt once from a
  fresh one. This time Census re-matched every address the same way: the response has the same
  SHA-256 as before (`0c9cd6ab…e5f6`), and no hospital-distance value changed. A later
  `--refresh-geocoder` can shift some hospital-distance values if Census re-matches addresses.

- **Research shortlist lists decision-ready towns (BUI-1995).** `lifescape research-report` no
  longer stops with an error when a town has validated evidence for every critical gate. The
  shortlist now puts that town in a "Decision ready" bucket and counts it in the field summary.

- **Whole numbers round the same in the browser (BUI-1487).** Miles, days, inches, feet, and
  density now round exact .5 ties half to even in the browser, as the server does, so a match
  card reads the same before and after it is re-rendered (for example 2.5 miles reads "2 miles").

- **Match list and checklist name every source (BUI-1488).** The match-list notice and the
  research checklist intro now name Census, NOAA climate normals, place character (USGS and
  Natural Earth), and CMS hospital data, instead of saying the matches come from Census data.

## 1.1.0 — 2026-10-20

### Fixed

- **Verification preview no longer flashes empty (BUI-1462).** The "What verification checks" panel stays hidden until its list of critical facts has loaded, and the Find places button is disabled in the served HTML (PR #58).

### Changed

- **Hospitals located by street address (BUI-1444).** Emergency hospitals are now placed by the
  Census Geocoder at their street address, with the pinned `Public_AR_Census2020` benchmark,
  instead of at their ZIP Code centroid. The ZIP Code centroid is used only for a facility the
  geocoder cannot match. Facilities left out fell from 103 to 23 of 4,435 (for example FLOWERS
  HOSPITAL, Dothan, AL, which has a PO Box ZIP Code), and large rural ZIP Codes no longer place a
  hospital far from its town. Catalog is now
  `us-places-acs2024-noaa1991-2020-character-hospital-v5`.

### Added

- **Match bands and feel summaries (BUI-1397).** Match cards and the comparison show a coarse
  band instead of a percentage: **Strong** when the total match is 0.85 or more, **Good**
  from 0.70 to below 0.85, and **Possible** below 0.70. Each match card also opens with a one-line
  summary of the town built only from its known catalog values; a missing value is not
  mentioned and is never imputed. Shortlists saved before bands existed get their band from the
  saved total match.
- **Hospital-access quality (BUI-1111).** Discovery now also matches on straight-line miles to the
  nearest emergency-capable hospital in the pinned CMS Hospital General Information file. Each
  town keeps the facility name as provenance and the match card names the facility and the miles.
  The distance is not drive time, uses the facility's ZIP Code centroid, stays null when no
  hospital is known, and never affects a gate or evidence-backed score. Catalog is now
  `us-places-acs2024-noaa1991-2020-character-hospital-v4`.
- **Place-character qualities (BUI-1396).** Discovery now also matches on elevation, distance to
  an ocean or Great Lake, distance to a metro of 1,000,000+ people, and whether the town is a
  suburb of one, so a lake-town example such as Traverse City, MI no longer returns an inland
  Minneapolis suburb first. Values come from public Natural Earth, USGS GNIS, and Census files;
  a value stays missing when its source has none. Catalog is now
  `us-places-acs2024-noaa1991-2020-character-v3`.
- **Climate qualities (BUI-1107).** Discovery now also matches on four NOAA 1991–2020 climate
  normals: freezing nights, hot days (90°F+), annual precipitation, and annual snowfall. Each
  town takes the nearest NOAA station within 30 miles, the Why panel names the station and
  distance, and a value stays missing (never zero) when no station qualifies. Two new one-tap
  styles, **Mild winters** and **Four seasons**. Catalog is now `us-places-acs2024-noaa1991-2020-v2`.

- **Side-by-side comparison.** With two or more kept towns, the shortlist shows a table of all six
  Census qualities and the discovery match band. Unknown values read "Unknown", never imputed.
  Climate rows appear with the Census rows.
- **Print or save as PDF** for the shortlist.
- **Official-source links** in the research checklist (Census profile, Medicare Care Compare, FCC
  broadband map, FEMA flood map, NOAA climate normals) for each finalist.

## 1.0.0 — 2026-10-04

First complete release. Lifescape finds U.S. places from towns you like, helps you keep a
shortlist, and then tests finalists against reviewed evidence.

### Added

- **Place discovery.** Deterministic, explainable town matches from a packaged, hash-verified
  catalog of 32,041 U.S. places built from the 2024 Census Gazetteer and ACS 2020–2024 five-year
  files (six qualities; recommendations from the 10,215 places with 2,500 or more people).
- **Guided local app.** One-click example, one-tap styles, optional fine-tuning and limits, ten
  match cards with reasons, trade-offs, unknowns, and **Why this place?**, Keep / Not for me /
  Unsure, and a shortlist that survives reloads with backup, export, and recovery.
- **Evidence handoff.** Per-finalist evidence state, a downloadable research checklist, advanced
  CSV import, and a comparison that runs only with reviewed evidence for at least two towns.
- **Traceability.** `docs/traceability.md` links every PRD requirement to design, code, and tests,
  enforced by `tests/test_traceability.py`.
- One-command install: `uvx --from git+https://github.com/buildproven/lifescape lifescape app`.

### Changed

- The primary journey is discovery first; reviewed CSV import is an advanced path. Reports save to
  `~/Lifescape` by default.
- Experimental Claude lead discovery now drops duplicate, exemplar, and excluded towns, requires at
  least eight usable leads, records the model id, and validates packets on the model.

### Not included in 1.0

Connectors for routing and broadband, evidence contradiction tracking, scenario-to-scenario
durability comparison, hosted accounts, and the five-household usability pilot. See
`docs/limitations.md`.
