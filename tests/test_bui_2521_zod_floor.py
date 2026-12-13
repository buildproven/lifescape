"""BUI-2521: the zod copy under @anthropic-ai/mcpb stays out of GHSA-mrhx-c7xc-m3w5.

`npm audit` reports GHSA-mrhx-c7xc-m3w5 (high, CWE-770: memory exhaustion while
validating oversized constrained collections) for every zod release below 4.6.6.
@anthropic-ai/mcpb 2.1.2 (the latest release) asks for `zod ^3.25.67`, and no 3.x
release carries the fix, so a `package.json` `overrides` entry raises it.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKFILE = ROOT / "package-lock.json"
PACKAGE_JSON = ROOT / "package.json"

# Requirement BUI-2521: every locked `zod` version shall be >= 4.6.6 (first patched
# release for GHSA-mrhx-c7xc-m3w5).
ZOD_FLOOR = (4, 6, 6)


def parse(text: str) -> tuple[int, ...]:
    core = text.split("+")[0].split("-")[0]
    return tuple(int(part) for part in core.split(".")[:3])


def locked_zod(lock: dict[str, object]) -> list[tuple[str, str]]:
    packages = lock.get("packages")
    assert isinstance(packages, dict), "package-lock.json has no 'packages' map"
    found: list[tuple[str, str]] = []
    for path, entry in packages.items():
        if path == "node_modules/zod" or path.endswith("/node_modules/zod"):
            assert isinstance(entry, dict) and isinstance(entry.get("version"), str), path
            found.append((path, entry["version"]))
    return found


def test_bui_2521_every_locked_zod_meets_floor() -> None:
    lock = json.loads(LOCKFILE.read_text(encoding="utf-8"))
    found = locked_zod(lock)
    assert found, "zod not found in package-lock.json"
    low = [(path, ver) for path, ver in found if parse(ver) < ZOD_FLOOR]
    assert not low, f"zod below 4.6.6 (GHSA-mrhx-c7xc-m3w5): {low}"


def test_bui_2521_override_raises_zod() -> None:
    package = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    override = package.get("overrides", {}).get("zod")
    assert isinstance(override, str), "package.json overrides has no zod entry"
    assert parse(override.lstrip("^~>=")) >= ZOD_FLOOR, override


def test_bui_2521_floor_rejects_vulnerable_releases() -> None:
    assert parse("3.25.76") < ZOD_FLOOR
    assert parse("4.6.5") < ZOD_FLOOR
    assert parse("4.6.6") >= ZOD_FLOOR
    lock = {
        "packages": {
            "node_modules/zod": {"version": "4.6.7"},
            "node_modules/@anthropic-ai/mcpb/node_modules/zod": {"version": "3.25.76"},
            "node_modules/zod-to-json-schema": {"version": "3.25.2"},
        }
    }
    low = [v for _, v in locked_zod(lock) if parse(v) < ZOD_FLOOR]
    assert low == ["3.25.76"]
