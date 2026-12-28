"""BUI-2817: the web packet export offers the approved provenance manifest beside the evidence.

The web download gave only the approved evidence CSV. The evidence audit accepts a metric only
when a per-metric manifest attaches its source, so auditing that download with
``lifescape audit-evidence`` reported every approved value as missing provenance. The live
connector is the stub in ``test_web``; its values are test fixtures, not real evidence.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from fastapi.testclient import TestClient
from test_web import (
    CompleteResearchEvidenceProvider,
    FakeDiscoveryProvider,
    MultiDiscoveryProvider,
)
from typer.testing import CliRunner

from lifescape.cli import app as cli_app
from lifescape.config import load_metrics, load_sources
from lifescape.evidence_audit import MANIFEST_COLUMNS, audit_manual_evidence
from lifescape.resources import bundled_config
from lifescape.web import create_app

REVIEWER = "Brett Stark"


def _complete_packet(client: TestClient) -> tuple[str, int]:
    packet = client.post(
        "/api/research/discover",
        json={"preferences": "A walkable retirement town with outdoor access."},
    ).json()
    selected = client.post(
        "/api/research/select",
        json={"packet_id": packet["packet_id"], "place_ids": ["asheville_nc", "bend_or"]},
    ).json()
    fetched = client.post(
        "/api/research/fetch",
        json={"packet_id": selected["packet_id"], "place_ids": ["asheville_nc", "bend_or"]},
    ).json()
    for observation in fetched["evidence"]:
        approved = client.post(
            "/api/research/approve-fetched",
            json={
                "packet_id": selected["packet_id"],
                "place_id": observation["place"]["place_id"],
                "metric_id": observation["metric_id"],
                "reviewer": REVIEWER,
            },
        )
        assert approved.status_code == 200
    return str(selected["packet_id"]), len(fetched["evidence"])


def _complete_client(tmp_path: Path) -> TestClient:
    return TestClient(
        create_app(
            tmp_path / "output",
            discovery_provider=MultiDiscoveryProvider(),
            research_evidence_provider=CompleteResearchEvidenceProvider(),
        ),
        base_url="http://127.0.0.1",
    )


def test_bui_2817_web_packet_export_offers_the_approved_provenance_manifest(
    tmp_path: Path,
) -> None:
    with _complete_client(tmp_path) as client:
        packet_id, approved_count = _complete_packet(client)
        evidence = client.get(f"/api/research/packets/{packet_id}/evidence.csv")
        manifest = client.get(f"/api/research/packets/{packet_id}/manifest.csv")

    assert evidence.status_code == 200
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("text/csv")
    assert manifest.headers["content-disposition"] == (
        f'attachment; filename="{packet_id}-approved-manifest.csv"'
    )
    rows = list(csv.DictReader(io.StringIO(manifest.text)))
    assert rows
    assert tuple(rows[0]) == MANIFEST_COLUMNS
    assert len(rows) == approved_count
    for row in rows:
        assert row["source_url"] == "https://api.census.gov/data/2025/acs/acs5/profile"
        assert row["notes"] == f"approved by {REVIEWER} in research packet {packet_id}"


def test_bui_2817_web_evidence_and_manifest_downloads_audit_with_no_findings(
    tmp_path: Path,
) -> None:
    with _complete_client(tmp_path) as client:
        packet_id, _ = _complete_packet(client)
        evidence_text = client.get(f"/api/research/packets/{packet_id}/evidence.csv").text
        manifest_text = client.get(f"/api/research/packets/{packet_id}/manifest.csv").text
    evidence = tmp_path / "evidence.csv"
    manifest = tmp_path / "manifest.csv"
    evidence.write_text(evidence_text, encoding="utf-8")
    manifest.write_text(manifest_text, encoding="utf-8")
    with bundled_config() as config:
        metrics = load_metrics(config)
        sources = load_sources(config)

    without_manifest = audit_manual_evidence(evidence, metrics, sources)
    with_manifest = audit_manual_evidence(evidence, metrics, sources, manifest_path=manifest)

    assert without_manifest.finding_count == len(without_manifest.entries) > 0
    assert with_manifest.finding_count == 0
    assert all(entry.validated_provenance is not None for entry in with_manifest.entries)


def test_bui_2817_cli_audit_of_web_downloads_reports_no_missing_provenance(
    tmp_path: Path,
) -> None:
    with _complete_client(tmp_path) as client:
        packet_id, _ = _complete_packet(client)
        evidence_text = client.get(f"/api/research/packets/{packet_id}/evidence.csv").text
        manifest_text = client.get(f"/api/research/packets/{packet_id}/manifest.csv").text
    evidence = tmp_path / "evidence.csv"
    manifest = tmp_path / "manifest.csv"
    evidence.write_text(evidence_text, encoding="utf-8")
    manifest.write_text(manifest_text, encoding="utf-8")
    output = tmp_path / "audit"

    with bundled_config() as config:
        result = CliRunner().invoke(
            cli_app,
            [
                "audit-evidence",
                "--evidence",
                str(evidence),
                "--manifest",
                str(manifest),
                "--config-dir",
                str(config),
                "--output-dir",
                str(output),
            ],
        )

    assert result.exit_code == 0, result.output
    assert '"findings": 0' in result.output


def test_bui_2817_web_manifest_export_refuses_an_incomplete_packet(tmp_path: Path) -> None:
    with TestClient(
        create_app(tmp_path / "output", discovery_provider=FakeDiscoveryProvider()),
        base_url="http://127.0.0.1",
    ) as client:
        packet = client.post(
            "/api/research/discover",
            json={
                "preferences": "Walkable four-season retirement town with nature.",
                "exemplar_towns": ["Traverse City, MI"],
            },
        ).json()
        exported = client.get(f"/api/research/packets/{packet['packet_id']}/manifest.csv")
        missing = client.get("/api/research/packets/missing/manifest.csv")

    assert exported.status_code == 422
    assert "critical evidence remains unapproved" in exported.json()["detail"]
    assert missing.status_code == 404
    assert "not available in this session" in missing.json()["detail"]


def test_bui_2817_hosted_demo_has_no_manifest_export(tmp_path: Path) -> None:
    with TestClient(
        create_app(tmp_path / "output", hosted_demo=True),
        base_url="https://lifescape.buildproven.ai",
    ) as client:
        exported = client.get("/api/research/packets/nope/manifest.csv")

    assert exported.status_code == 404
    assert "hosted site has no application API" in exported.json()["detail"]
