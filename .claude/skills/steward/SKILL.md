---
name: steward
description: House rules for /ship watches and PR Steward in this repository
user-invocable: false
disable-model-invocation: true
---

How to tend pull requests here. Read `CLAUDE.md` first; its invariants win over anything below.

## Install

- Python 3.12 with `uv`: `uv sync --extra dev` (or `.venv/bin/pip install -e ".[dev]"`).
- Frontend tooling: `npm ci`. Browser tests also need `uv run playwright install chromium`.
- Skip a line that installs or downloads if the checkout already has it.

## Commands

Run these from the repository root. Run the narrowest one that covers the change, then the full
gate before you say a PR is ready.

- Tests: `.venv/bin/pytest` (parallel). One test: `.venv/bin/pytest -n 0 tests/test_gates.py::test_name`.
- Do not use `-p no:xdist`. Run `tests/test_user_journey.py` (Playwright) on its own, never beside
  another pytest run.
- Types: `.venv/bin/mypy src` (strict).
- Lint: `.venv/bin/ruff check .` and `.venv/bin/ruff format --check .`.
- Frontend: `npm run quality:frontend`.
- Full gate: `npm run quality:check` (prettier, eslint, stylelint, ruff format, mypy, pytest with
  a 90% coverage floor, `uv build`).
- Methodology changes (gates, normalization, scoring, sensitivity, source policy, missing data)
  also run `.venv/bin/lifescape benchmark --output-dir outputs/benchmark`.

## Checks that matter

- `quality` (workflow "Quality") is the required check. Work on it when it fails.
- `main` must be up to date: when a PR is behind, run `gh pr update-branch`, do not merge `main`
  in by hand.
- Fix Important findings from Code Review. Leave comments from human reviewers to the author.

## Never touch

- Anything under `src/lifescape/data/` by hand (`place-catalog.csv.gz` and its manifest). Rebuild
  with `python scripts/build_place_catalog.py` and check with `--verify`, only when the PR is
  about the catalog.
- `uv.lock` and `package-lock.json` by hand: regenerate with `uv lock` or `npm install`.
- `.env*` files, secrets, or tokens. Never print or commit one.
- `.github/workflows/` and `.claude/skills/steward/` unless the PR is about them.
- Test fixtures or evidence data to make a failing test pass. Fix the code. Never skip, disable,
  or loosen a test or a gate to get green.
- The benchmark data under `data/benchmarks/`: it is synthetic and must stay labelled synthetic.

## Rules

- Turn on auto-merge for every PR (Brett, 2026-12-11: "merges should be automatic"): `gh api -X PUT repos/buildproven/lifescape/pulls/<n>/ccr/auto_merge -f merge_method=squash`. GitHub merges once `quality` passes. Never merge on a failed check, and never approve.
- Never rewrite history on a branch you did not open, and never push an empty commit to re-run CI.
- Keep the PR description's `Closes BUI-XXX` and PRD trace; do not edit them away.
- Preserve the invariants: no invented or imputed evidence, unknown critical gates block a
  candidate, discovery (Tier C) never affects a gate or score, provenance and observation dates
  stay in reports and SQLite output.
