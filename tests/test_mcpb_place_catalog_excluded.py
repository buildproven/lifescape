"""BUI-2431: ``make mcpb`` keeps the build-only ``data/place-catalog/`` inputs out of the bundle.

Only ``scripts/build_place_catalog.py`` reads ``data/place-catalog/census-geocoder-response.csv``;
the runtime reads the packaged catalog under ``src/lifescape/data/`` and
``data/benchmarks/evidence.csv``, so those stay in ``lifescape.mcpb``.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from test_mcpb_package import MCPB, _ignore_patterns, _make_mcpb, _working_checkout

GEOCODER_RESPONSE = "data/place-catalog/census-geocoder-response.csv"
RUNTIME_DATA = (
    "data/benchmarks/evidence.csv",
    "src/lifescape/data/place-catalog.csv.gz",
    "src/lifescape/data/place-catalog.manifest.json",
)


def test_mcpbignore_lists_the_build_only_place_catalog_inputs() -> None:
    patterns = _ignore_patterns()

    # mcpb checks a directory by its bare path, so the rule carries no trailing slash.
    assert "data/place-catalog" in patterns
    assert "data" not in patterns
    assert "data/benchmarks" not in patterns


def test_make_mcpb_leaves_out_the_place_catalog_inputs(tmp_path: Path) -> None:
    checkout, files = _working_checkout(tmp_path)
    assert GEOCODER_RESPONSE in files
    for name in RUNTIME_DATA:
        assert name in files

    completed = _make_mcpb(checkout)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    with zipfile.ZipFile(checkout / MCPB) as archive:
        bundled = set(archive.namelist())
    assert not [name for name in bundled if name.startswith("data/place-catalog/")]
    assert "data/place-catalog" not in bundled
    for name in RUNTIME_DATA:
        assert name in bundled
