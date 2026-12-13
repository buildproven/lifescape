"""BUI-2520: clear the npm audit advisories for zod (high) and colord (moderate).

`npm audit` flagged `zod` < 4.6.6 (high, GHSA-mrhx-c7xc-m3w5), pulled in by the pinned
`@anthropic-ai/mcpb` devDependency, which asks for `zod ^3.25.67` and has no release
that fixes it. `colord` 2.9.3 (moderate, GHSA-2wm5-q62r-hmrv) came in through stylelint.
`package.json` `overrides` raise both; mcpb 2.1.2 uses only zod APIs that zod 4 keeps,
so `mcpb validate` still accepts the real manifest and still rejects a bad one.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCKFILE = ROOT / "package-lock.json"
MCPB = ROOT / "node_modules" / ".bin" / "mcpb"

# First patched release for each advisory.
PATCHED = {"zod": (4, 6, 6), "colord": (2, 9, 4)}


def _version(text: str) -> tuple[int, ...]:
    core = text.split("+")[0].split("-")[0]
    return tuple(int(part) for part in core.split(".")[:3])


def _locked(name: str) -> list[tuple[str, str]]:
    packages = json.loads(LOCKFILE.read_text("utf-8"))["packages"]
    return [
        (path, entry["version"])
        for path, entry in packages.items()
        if path == f"node_modules/{name}" or path.endswith(f"/node_modules/{name}")
    ]


@pytest.mark.parametrize("name", sorted(PATCHED))
def test_bui_2520_every_locked_copy_is_patched(name: str) -> None:
    found = _locked(name)
    assert found, f"{name} not found in package-lock.json"
    floor = PATCHED[name]
    low = [(path, ver) for path, ver in found if _version(ver) < floor]
    assert not low, f"{name} below {'.'.join(map(str, floor))}: {low}"


@pytest.mark.parametrize("name", sorted(PATCHED))
def test_bui_2520_override_keeps_the_patched_floor(name: str) -> None:
    overrides = json.loads((ROOT / "package.json").read_text("utf-8"))["overrides"]
    spec = overrides.get(name)
    assert isinstance(spec, str), f"package.json overrides must pin {name}"
    assert spec[0] in "^~", f"{name} override must be a caret or tilde range, got {spec!r}"
    assert _version(spec[1:]) >= PATCHED[name]


def test_bui_2520_version_floor_rejects_vulnerable_releases() -> None:
    assert _version("3.25.76") < PATCHED["zod"]
    assert _version("4.6.5") < PATCHED["zod"]
    assert _version("4.6.6") >= PATCHED["zod"]
    assert _version("2.9.3") < PATCHED["colord"]
    assert _version("2.9.7") >= PATCHED["colord"]


def _validate(manifest: Path) -> subprocess.CompletedProcess[str]:
    assert MCPB.exists(), "run npm ci to install mcpb"
    return subprocess.run(
        [str(MCPB), "validate", str(manifest)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_bui_2520_mcpb_on_patched_zod_accepts_the_manifest() -> None:
    completed = _validate(ROOT / "manifest.json")
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "validation passes" in completed.stdout


def test_bui_2520_mcpb_on_patched_zod_rejects_a_bad_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"manifest_version": "0.3", "name": 1}), "utf-8")
    completed = _validate(manifest)
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert "Manifest validation failed" in output
    for field in ("name", "version", "description", "author", "server"):
        assert f"- {field}:" in output
