# Review instructions

Lifescape helps a person decide where to retire. A wrong rank can steer a large life decision, so
review for decision integrity first. The governing rule: preferences and examples discover; gates
eliminate; weights rank; evidence decides; uncertainty remains visible.

## What Important means here

Mark a finding Important when a change could make a town look better or safer than the evidence
supports. Examples:

- A value reaches ranking, a gate, or a report without the owner's approval. Fetched values
  (Census ACS, NOAA) are proposals until the named human owner approves each one. An AI or model
  name must never be the approving reviewer.
- A missing, failed, or unknown value is imputed, defaulted, averaged, or silently dropped. Missing
  stays null and visible.
- A critical gate that is unknown or failed stops blocking a candidate, a blocked town appears in a
  ranking, or a gate is added, loosened, or reordered without tests.
- Tier C discovery output (catalog leads, example-town matches) influences a gate, a score, or
  evidence. Discovery finds; it never decides.
- Synthetic benchmark data is shown or described as real-world evidence.
- Data deletion is incomplete or too broad: `delete_my_data` must remove all of the caller's own
  data (packets, approvals, runs, reports, discovery state) and nothing belonging to anyone else.
  Check every table or store a new feature writes to, and the order of deletes and commits.
- An auth, owner-check, or per-user scoping gap on a hosted MCP tool or route.

## Public data: sourcing and dates

For any code or data that reads Census ACS or NOAA values, check that:

- the source, the vintage or period (for example ACS 5-year release, NOAA 1991–2020 normals), the
  geography, and the observation date are kept with the value and shown in reports and SQLite
  output;
- a station or geography substitution (NOAA nearest station within 30 miles) is recorded, not
  hidden, and a farther match yields null, not a guess;
- units and margins of error are not dropped or mixed across vintages;
- a source that is not allowed by the source policy in `config/` is not added to a connector.

## Always check

- Methodology changes (gates, normalization, scoring, sensitivity, source policy, missing data)
  come with tests for each stage they touch, including the missing-data path.
- Adding a catalog field touches every place CLAUDE.md lists: `SCORED_FIELDS`, `CATALOG_COLUMNS`,
  the build script's `FIELD_DEFINITIONS`, labels in `static/app.js`, the data dictionary, and the
  test fixtures. The catalog hash must still verify.
- New or changed MCP tools say plainly that discovery results are leads, never refuse the
  approval rule, and never give a purchase recommendation.
- Config validation stays strict. Python 3.12 compatibility holds.
- User-facing text does not claim a town is "verified" or "recommended" when evidence is unapproved.

## Do not report

- Anything CI already enforces: Ruff, mypy, Prettier, ESLint, Stylelint, formatting.
- `uv.lock`, `package-lock.json`, and the packaged catalog under `src/lifescape/data/`, unless the
  PR is about them.
- Style, naming, and refactoring preferences. Cap Nits at five per review.
