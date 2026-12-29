"""BUI-2847: every locked `minimatch` copy stays above 11.0.9.

GHSA-3924-r96c-gp9w (low, "Proto Key Bypasses Cache-Key Weighting in minimatch's
Shared Matcher Cache") affects `minimatch` >= 11.0.6, <= 11.0.9; the first patched
release is 11.0.10. Dependabot raised the lockfile from 11.0.9 to 11.0.21 (#173).
`minimatch` is a transitive dev dependency, so nothing in `package.json` pins it.
This test fails if the lockfile drops any copy back to 11.0.9 or lower.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKFILE = ROOT / "package-lock.json"

# Requirement BUI-2847: every locked `minimatch` version shall be >= 11.0.10.
MINIMATCH_FLOOR = (11, 0, 10)


def _version(text: str) -> tuple[int, ...]:
    core = text.split("+")[0].split("-")[0]
    return tuple(int(part) for part in core.split(".")[:3])


def _locked(packages: dict[str, dict[str, str]], name: str) -> list[tuple[str, str]]:
    return [
        (path, entry["version"])
        for path, entry in packages.items()
        if path == f"node_modules/{name}" or path.endswith(f"/node_modules/{name}")
    ]


def _below_floor(packages: dict[str, dict[str, str]]) -> list[tuple[str, str]]:
    return [
        (path, ver)
        for path, ver in _locked(packages, "minimatch")
        if _version(ver) < MINIMATCH_FLOOR
    ]


def test_bui_2847_every_locked_minimatch_is_above_11_0_9() -> None:
    packages = json.loads(LOCKFILE.read_text("utf-8"))["packages"]
    found = _locked(packages, "minimatch")
    assert found, "minimatch not found in package-lock.json"
    low = _below_floor(packages)
    assert not low, f"minimatch at or below 11.0.9 (GHSA-3924-r96c-gp9w): {low}"


def test_bui_2847_floor_rejects_vulnerable_range_and_checks_nested_copies() -> None:
    assert _version("11.0.9") < MINIMATCH_FLOOR
    assert _version("11.0.6") < MINIMATCH_FLOOR
    assert _version("11.0.10") >= MINIMATCH_FLOOR
    assert _version("11.0.21") >= MINIMATCH_FLOOR
    assert _version("12.0.0-rc.1") >= MINIMATCH_FLOOR
    packages = {
        "node_modules/minimatch": {"version": "11.0.21"},
        "node_modules/glob/node_modules/minimatch": {"version": "11.0.9"},
        "node_modules/minimatchy": {"version": "1.0.0"},
    }
    assert _below_floor(packages) == [("node_modules/glob/node_modules/minimatch", "11.0.9")]
