"""BUI-2835: package.json, package-lock.json and manifest.json carry the pyproject.toml version."""

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _json(name: str) -> dict[str, object]:
    data = json.loads((ROOT / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _pyproject_version() -> str:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        version = tomllib.load(handle)["project"]["version"]
    assert isinstance(version, str)
    return version


def test_bui_2835_manifest_version_equals_pyproject() -> None:
    assert _json("manifest.json")["version"] == _pyproject_version()


def test_bui_2835_package_json_version_equals_pyproject() -> None:
    assert _json("package.json")["version"] == _pyproject_version()


def test_bui_2835_package_lock_root_versions_equal_pyproject() -> None:
    lock = _json("package-lock.json")
    packages = lock["packages"]
    assert isinstance(packages, dict)
    root_package = packages[""]
    assert isinstance(root_package, dict)
    assert lock["version"] == _pyproject_version()
    assert root_package["version"] == _pyproject_version()
