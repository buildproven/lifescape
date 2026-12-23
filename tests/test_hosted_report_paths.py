"""BUI-2426: hosted comparison results name no server path; the local server keeps its paths."""

from __future__ import annotations

from pathlib import Path

from test_report_contents import (
    EVIDENCE,
    LAKE_GENEVA,
    NEW_BERN,
    _calls,
    _compare_on_packet,
    _export,
    _ok,
)
from test_store_contract import _sqlite_url

from lifescape.store import LocalStore, RunReportIndex
from lifescape.store_db import DatabaseStore


def test_bui_2426_the_database_store_returns_no_report_paths(tmp_path: Path) -> None:
    store = DatabaseStore.from_url(_sqlite_url(tmp_path / "hosted.sqlite"))
    output_dir = tmp_path / "server"

    compared = _compare_on_packet(output_dir, store)
    exported = _ok(_export(output_dir, store, compared["run_id"]))
    index = store.get_run_index(compared["run_id"])

    assert compared["reports"] == {}
    assert exported["reports"] == {}
    assert compared["run_id"] in exported["markdown"]
    assert set(exported["csv"]) == {"ranking_csv", "sensitivity_csv"}
    assert index is not None
    assert index.reports == {}
    assert str(tmp_path) not in str(compared) + str(exported)


def test_bui_2426_an_index_saved_with_paths_exports_without_them(tmp_path: Path) -> None:
    store = DatabaseStore.from_url(_sqlite_url(tmp_path / "hosted.sqlite"))
    run_id = "a" * 16
    store.save_run_index(
        RunReportIndex(
            run_id=run_id,
            reports={"markdown": "/var/task/reports/comparison.md"},
            sha256={"markdown": "b" * 64},
            contents={"markdown": "# Saved comparison"},
        )
    )

    exported = _ok(_export(tmp_path / "server", store, run_id))

    assert exported["reports"] == {}
    assert exported["markdown"] == "# Saved comparison"


def test_bui_2426_the_local_store_keeps_the_report_paths(tmp_path: Path) -> None:
    arguments = {
        "place_ids": [LAKE_GENEVA, NEW_BERN],
        "evidence_path": str(EVIDENCE),
        "as_of": "2026-01-01",
    }
    store = LocalStore(tmp_path)
    compared = _ok(_calls(tmp_path, store, [("compare_finalists", arguments)])[0])
    exported = _ok(_export(tmp_path, store, compared["run_id"]))

    assert Path(compared["reports"]["markdown"]).is_file()
    assert exported["reports"] == compared["reports"]
