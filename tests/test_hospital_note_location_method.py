"""The match card hospital note states how the facility was located (BUI-2453; PRD G3).

Found by keel while building BUI-1491: `hospitalSourceNote` in app.js said every distance went
"to the facility's ZIP Code centroid", but since BUI-1444 most facilities are placed at their
street address by the Census Geocoder (`census_geocoder`) and only unmatched ones fall back to
their ZIP Code Tabulation Area centroid (`zcta_centroid`). The API sends the method as
`hospital_source.location_method`; snapshots saved before it existed have none.

The browser test starts a Playwright page; run this file on its own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright
from test_match_card_journey import running_app, watch_errors

from lifescape.discovery import HOSPITAL_LOCATION_METHODS


def _item(location_method: str | None) -> dict[str, Any]:
    source: dict[str, Any] = {"facility": "010001", "name": "ONE <HOSPITAL>", "miles": 8.3}
    if location_method is not None:
        source["location_method"] = location_method
    return {
        "fields": [{"field": "hospital_distance_mi", "targeted": True}],
        "hospital_source": source,
    }


def _notes(tmp_path: Path, items: list[dict[str, Any]]) -> list[str]:
    with running_app(tmp_path / "output") as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        errors = watch_errors(page)
        page.goto(url)
        page.get_by_role("heading", name="Where might you want to live?").wait_for()
        notes: list[str] = page.evaluate(
            "items => items.map((item) => hospitalSourceNote(item))", items
        )
        browser.close()
    assert errors == []
    return notes


def test_bui_2453_hospital_note_names_each_location_method(tmp_path: Path) -> None:
    assert HOSPITAL_LOCATION_METHODS == ("census_geocoder", "zcta_centroid")
    geocoded, centroid, legacy, unknown = _notes(
        tmp_path,
        [_item("census_geocoder"), _item("zcta_centroid"), _item(None), _item("rooftop")],
    )

    assert "facility's street address (Census Geocoder)" in geocoded
    assert "ZIP Code" not in geocoded

    assert "centroid of the facility's ZIP Code Tabulation Area" in centroid
    assert "the Census Geocoder could not match its street address" in centroid
    assert "street address (Census Geocoder)" not in centroid

    # A snapshot saved before location_method existed, or an unknown value, never claims a method.
    for note in (legacy, unknown):
        assert "how the facility was located is not recorded" in note
        assert "ZIP Code" not in note and "street address" not in note

    for note in (geocoded, centroid, legacy, unknown):
        assert "straight-line miles from the town centroid" in note
        assert "not drive time" in note
        assert "ONE &lt;HOSPITAL&gt;, 8.3 mi." in note
        assert "<HOSPITAL>" not in note
