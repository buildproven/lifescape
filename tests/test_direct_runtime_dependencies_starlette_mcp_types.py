"""The runtime imports starlette and mcp_types directly, so the project declares them directly.

Without this, starlette arrives only through fastapi and mcp, and mcp_types only
through mcp. A future release of either that drops or moves them would break the
web app, the hosted MCP server, and the OAuth server (BUI-2480).
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
SOURCE = REPOSITORY / "src" / "lifescape"

# Import name -> distribution name for the packages this card declares.
DIRECT = {"starlette": "starlette", "mcp_types": "mcp-types"}

# The floor each declaration must keep: never below what the packages that
# already pull it in require (mcp 2.3 pins mcp-types 2.3; sse-starlette 3.6,
# which mcp requires, needs starlette >= 0.49.1).
FLOORS = {"starlette": ">=0.49.1", "mcp-types": ">=2.3"}


def _requirement_name(requirement: str) -> str:
    match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
    assert match, requirement
    return re.sub(r"[-_.]+", "-", match.group(0)).lower()


def _pyproject() -> dict[str, object]:
    return tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))


def _runtime_requirements() -> dict[str, str]:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    return {_requirement_name(item): item for item in project["dependencies"]}


def _dev_requirements() -> set[str]:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    return {_requirement_name(item) for item in project["optional-dependencies"]["dev"]}


def _lock_packages() -> list[dict[str, object]]:
    lock = tomllib.loads((REPOSITORY / "uv.lock").read_text(encoding="utf-8"))
    packages = lock["package"]
    assert isinstance(packages, list)
    return packages


def _lock_entry(name: str) -> dict[str, object]:
    for package in _lock_packages():
        if package["name"] == name:
            return package
    raise AssertionError(f"uv.lock has no {name} package")


def _release(version: str) -> tuple[int, ...]:
    match = re.match(r"\d+(?:\.\d+)*", version)
    assert match, version
    return tuple(int(part) for part in match.group(0).split("."))


def _imports_by_file() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in SOURCE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
        found[path.name] = modules
    return found


@pytest.mark.parametrize(("module", "distribution"), sorted(DIRECT.items()))
def test_runtime_source_imports_the_package(module: str, distribution: str) -> None:
    importers = {name for name, modules in _imports_by_file().items() if module in modules}
    assert importers, distribution


def test_oauth_server_imports_starlette() -> None:
    assert "starlette" in _imports_by_file()["oauth.py"]


@pytest.mark.parametrize("distribution", sorted(DIRECT.values()))
def test_pyproject_declares_package_as_runtime_dependency(distribution: str) -> None:
    runtime = _runtime_requirements()
    assert distribution in runtime
    assert ";" not in runtime[distribution], "a runtime dependency has no environment marker"
    assert distribution not in _dev_requirements(), "declare it once, as a runtime dependency"


@pytest.mark.parametrize(("distribution", "floor"), sorted(FLOORS.items()))
def test_runtime_floor_is_not_below_what_dependents_require(distribution: str, floor: str) -> None:
    assert floor in _runtime_requirements()[distribution]


@pytest.mark.parametrize("distribution", sorted(DIRECT.values()))
def test_lockfile_records_package_as_direct_runtime_dependency(distribution: str) -> None:
    entry = _lock_entry("lifescape")
    dependencies = entry["dependencies"]
    assert isinstance(dependencies, list)
    assert distribution in {item["name"] for item in dependencies}

    metadata = entry["metadata"]
    assert isinstance(metadata, dict)
    declared = [item for item in metadata["requires-dist"] if item["name"] == distribution]
    assert len(declared) == 1
    assert "marker" not in declared[0], "the lock records it without the dev extra"
    assert declared[0]["specifier"] in _runtime_requirements()[distribution]


@pytest.mark.parametrize("distribution", sorted(DIRECT.values()))
def test_locked_version_is_inside_the_declared_range(distribution: str) -> None:
    version = _lock_entry(distribution)["version"]
    assert isinstance(version, str)
    requirement = _runtime_requirements()[distribution]
    lower = re.search(r">=\s*([0-9][0-9.]*)", requirement)
    upper = re.search(r"<\s*([0-9][0-9.]*)", requirement)
    assert lower and upper, "declare a floor and a major-version ceiling"
    assert _release(lower.group(1)) <= _release(version) < _release(upper.group(1))


def test_mcp_types_range_holds_the_version_mcp_pins() -> None:
    mcp = _lock_entry("mcp")
    mcp_types = _lock_entry("mcp-types")
    assert mcp["version"] == mcp_types["version"], "mcp pins mcp-types to its own version"
