"""BUI-2526: the engine version in reports equals the package version in pyproject.toml."""

import tomllib
from pathlib import Path

import lifescape
from lifescape import pipeline

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _pyproject_version() -> str:
    with PYPROJECT.open("rb") as handle:
        version = tomllib.load(handle)["project"]["version"]
    assert isinstance(version, str)
    return version


def test_bui_2526_package_version_equals_pyproject() -> None:
    assert lifescape.__version__ == _pyproject_version()


def test_bui_2526_pipeline_engine_version_equals_pyproject() -> None:
    # pipeline.py writes this value as engine_version in reports and SQLite runs.
    assert pipeline.__version__ == _pyproject_version()
