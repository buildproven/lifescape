"""BUI-2433 (and BUI-2432): a packet's approved critical values audit as ready.

A packet's approved evidence is exported one metric per row with its own source block. The
audit accepts a metric only when a per-metric provenance manifest attaches its source, so the
packet must carry that manifest too; without it, explain_town reported every approved critical
value as unresolved and never called a fully approved town decision ready. The live connector
is the stub in ``test_mcp_packet_evidence``; its values are test fixtures, not real evidence.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from test_mcp_packet_evidence import (
    CRITICAL,
    LAKE_GENEVA,
    NEW_BERN,
    REVIEWER,
    _approve,
    _approved_packet,
    _call,
    _fetch,
    _ok,
    _text,
)

from lifescape.config import load_metrics, load_sources
from lifescape.evidence_audit import MANIFEST_COLUMNS, audit_manual_evidence
from lifescape.research import ResearchError, export_approved_evidence, export_approved_manifest
from lifescape.resources import bundled_config
from lifescape.store import LocalStore

FIXTURES = Path(__file__).parent / "fixtures" / "mcp"
NEW_BERN_MANIFEST = FIXTURES / "new-bern-manifest.csv"


def test_bui_2433_explain_town_reports_an_approved_packet_town_as_decision_ready(
    tmp_path: Path,
) -> None:
    output = tmp_path / "mcp"
    packet_id = _approved_packet(output)

    card = _ok(_call(output, "explain_town", {"place_id": NEW_BERN, "packet_id": packet_id}))

    assert card["unresolved_critical_metrics"] == []
    assert card["next_actions"] == []
    assert card["bucket"] == "Decision ready"


def test_bui_2433_explain_town_keeps_a_partly_approved_packet_town_resolved(
    tmp_path: Path,
) -> None:
    output = tmp_path / "mcp"
    packet_id = _fetch(output)
    _approve(output, packet_id, (NEW_BERN,))

    approved = _ok(_call(output, "explain_town", {"place_id": NEW_BERN, "packet_id": packet_id}))
    open_town = _ok(
        _call(output, "explain_town", {"place_id": LAKE_GENEVA, "packet_id": packet_id})
    )

    assert approved["bucket"] == "Decision ready"
    assert approved["unresolved_critical_metrics"] == []
    assert open_town["bucket"] == "Insufficient evidence"
    assert sorted(open_town["unresolved_critical_metrics"]) == sorted(CRITICAL)


def test_bui_2433_inspect_evidence_audits_approved_packet_values_as_ready(
    tmp_path: Path,
) -> None:
    output = tmp_path / "mcp"
    packet_id = _approved_packet(output)

    inspected = _ok(_call(output, "inspect_evidence", {"packet_id": packet_id}))

    assert inspected["observation_count"] == 2 * len(CRITICAL)
    assert inspected["finding_count"] == 0


def test_bui_2433_packet_id_with_manifest_path_is_refused(tmp_path: Path) -> None:
    output = tmp_path / "mcp"
    packet_id = _approved_packet(output)

    for tool, arguments in (
        ("explain_town", {"place_id": NEW_BERN}),
        ("inspect_evidence", {}),
    ):
        result = _call(
            output,
            tool,
            {**arguments, "packet_id": packet_id, "manifest_path": str(NEW_BERN_MANIFEST)},
        )
        assert result.is_error, tool
        assert "manifest_path" in _text(result), tool
        assert "packet_id" in _text(result), tool


def test_bui_2433_export_approved_manifest_attaches_each_approved_source(
    tmp_path: Path,
) -> None:
    output = tmp_path / "mcp"
    packet_id = _approved_packet(output)
    stored = LocalStore(output).get_packet(packet_id)
    assert stored is not None
    with bundled_config() as config:
        metrics = load_metrics(config)
        sources = load_sources(config)
    evidence = tmp_path / "evidence.csv"
    manifest = tmp_path / "manifest.csv"
    evidence.write_text(export_approved_evidence(stored.promotions, metrics), encoding="utf-8")
    manifest.write_text(export_approved_manifest(stored.promotions), encoding="utf-8")

    rows = list(csv.DictReader(io.StringIO(manifest.read_text(encoding="utf-8"))))
    without_manifest = audit_manual_evidence(evidence, metrics, sources)
    with_manifest = audit_manual_evidence(evidence, metrics, sources, manifest_path=manifest)

    assert tuple(rows[0]) == MANIFEST_COLUMNS
    assert len(rows) == len(stored.promotions) == 2 * len(CRITICAL)
    by_key = {(row["place_id"], row["metric_id"]): row for row in rows}
    for item in stored.promotions:
        row = by_key[(item.observation.place.place_id, item.observation.metric_id)]
        assert float(row["value"]) == item.observation.raw_value
        assert row["source_url"] == item.observation.source.url
        assert row["source_title"] == item.observation.source.title
        assert row["observed_at"] == item.observation.observed_at.isoformat()
        assert row["notes"] == f"approved by {REVIEWER} in research packet {packet_id}"
    assert without_manifest.finding_count == len(without_manifest.entries)
    assert with_manifest.finding_count == 0
    assert all(entry.validated_provenance is not None for entry in with_manifest.entries)


def test_bui_2433_export_approved_manifest_refuses_duplicate_approvals(tmp_path: Path) -> None:
    output = tmp_path / "mcp"
    packet_id = _approved_packet(output)
    stored = LocalStore(output).get_packet(packet_id)
    assert stored is not None

    with pytest.raises(ResearchError, match="multiple approved observations"):
        export_approved_manifest((*stored.promotions, stored.promotions[0]))


def test_bui_2433_export_approved_manifest_of_no_promotions_is_a_header() -> None:
    text = export_approved_manifest(())

    assert text == ",".join(MANIFEST_COLUMNS) + "\n"
