"""BUI-2846: clear the npm audit advisories for es-toolkit (high) and postcss-selector-parser.

`npm audit` flagged `es-toolkit` >=1.26.0 <1.53.1 (high, GHSA-mc5p-3gj7-h877: `compat`
`template` compiles attacker-controlled options into executable source) and
`postcss-selector-parser` 7.0.0 - 7.1.7 (moderate, GHSA-67xj-gfww-g738: quadratic
selector parsing). Both are transitive dev dependencies (commitlint and stylelint), and
both have a fix inside the declared ranges, so a lockfile bump clears them. This test
fails if the lockfile drops a copy below the first patched release.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCKFILE = ROOT / "package-lock.json"

# First patched release for each advisory.
PATCHED = {"es-toolkit": (1, 53, 1), "postcss-selector-parser": (7, 1, 8)}


def _version(text: str) -> tuple[int, ...]:
    core = text.split("+")[0].split("-")[0]
    return tuple(int(part) for part in core.split(".")[:3])


def _locked(packages: dict[str, dict[str, str]], name: str) -> list[tuple[str, str]]:
    return [
        (path, entry["version"])
        for path, entry in packages.items()
        if path == f"node_modules/{name}" or path.endswith(f"/node_modules/{name}")
    ]


@pytest.mark.parametrize("name", sorted(PATCHED))
def test_bui_2846_every_locked_copy_is_patched(name: str) -> None:
    packages = json.loads(LOCKFILE.read_text("utf-8"))["packages"]
    found = _locked(packages, name)
    assert found, f"{name} not found in package-lock.json"
    floor = PATCHED[name]
    low = [(path, ver) for path, ver in found if _version(ver) < floor]
    assert not low, f"{name} below {'.'.join(map(str, floor))}: {low}"


def test_bui_2846_version_floor_rejects_vulnerable_releases() -> None:
    assert _version("1.26.0") < PATCHED["es-toolkit"]
    assert _version("1.49.0") < PATCHED["es-toolkit"]
    assert _version("1.53.0") < PATCHED["es-toolkit"]
    assert _version("1.53.1") >= PATCHED["es-toolkit"]
    assert _version("1.54.0") >= PATCHED["es-toolkit"]
    assert _version("7.0.0") < PATCHED["postcss-selector-parser"]
    assert _version("7.1.7") < PATCHED["postcss-selector-parser"]
    assert _version("7.1.8") >= PATCHED["postcss-selector-parser"]
    assert _version("7.2.1") >= PATCHED["postcss-selector-parser"]


def test_bui_2846_nested_copies_are_checked() -> None:
    packages = {
        "node_modules/es-toolkit": {"version": "1.54.0"},
        "node_modules/a/node_modules/es-toolkit": {"version": "1.49.0"},
        "node_modules/es-toolkit-extra": {"version": "0.0.1"},
    }
    found = _locked(packages, "es-toolkit")
    assert sorted(found) == [
        ("node_modules/a/node_modules/es-toolkit", "1.49.0"),
        ("node_modules/es-toolkit", "1.54.0"),
    ]
    low = [v for _, v in found if _version(v) < PATCHED["es-toolkit"]]
    assert low == ["1.49.0"]


def test_bui_2846_lockfile_has_no_dangling_dependency() -> None:
    """The bump drops `cssesc` from postcss-selector-parser; the lock must stay consistent."""
    packages = json.loads(LOCKFILE.read_text("utf-8"))["packages"]
    parser = packages["node_modules/postcss-selector-parser"]
    for dep in parser.get("dependencies", {}):
        assert any(
            path == f"node_modules/{dep}" or path.endswith(f"/node_modules/{dep}")
            for path in packages
        ), f"postcss-selector-parser needs {dep}, which is not locked"
