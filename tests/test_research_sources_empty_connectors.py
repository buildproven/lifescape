"""BUI-2427: an explicit empty connectors tuple must not fall back to the live connectors.

``ConnectorEvidenceProvider(connectors=())`` means "fetch from no connectors"; only an
unset (``None``) value selects the default public-data connectors that reach the network.
"""

from __future__ import annotations

import pytest

from lifescape import research_sources
from lifescape.models import PlaceRecord
from lifescape.research import DiscoveryLead, ResearchPacket, SearchBrief, create_packet
from lifescape.research_sources import ConnectorEvidenceProvider


class _NetworkConnectorBuilt(AssertionError):
    pass


def _forbid_live_connectors(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise _NetworkConnectorBuilt("a live network connector was built")

    monkeypatch.setattr(research_sources, "CensusAcsConnector", refuse)
    monkeypatch.setattr(research_sources, "NoaaGsoyConnector", refuse)


def _packet_with_live_geographies() -> ResearchPacket:
    return create_packet(
        SearchBrief(preferences="A walkable retirement town with outdoor access."),
        (
            DiscoveryLead(
                place=PlaceRecord(place_id="asheville_nc", name="Asheville", state="NC"),
                rationale="fixture lead",
                connector_geographies={
                    "census_acs": "37:0210400",
                    "noaa_gsoy": "USW00003812:2024",
                },
            ),
        ),
    )


def test_bui_2427_empty_connectors_tuple_builds_no_live_connector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_live_connectors(monkeypatch)

    provider = ConnectorEvidenceProvider(connectors=())
    result = provider.fetch(_packet_with_live_geographies())

    assert result.observations == ()
    assert result.errors == {}


def test_bui_2427_empty_connectors_from_environment_builds_no_live_connector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(research_sources.GEOGRAPHIES_ENV, raising=False)
    _forbid_live_connectors(monkeypatch)

    result = ConnectorEvidenceProvider.from_environment(connectors=()).fetch(
        _packet_with_live_geographies()
    )

    assert result.observations == ()
    assert result.errors == {}


def test_bui_2427_unset_connectors_still_selects_default_live_connectors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_live_connectors(monkeypatch)

    with pytest.raises(_NetworkConnectorBuilt):
        ConnectorEvidenceProvider()
    with pytest.raises(_NetworkConnectorBuilt):
        ConnectorEvidenceProvider(connectors=None)
