"""BUI-2772: demo "How this field was found." step text starts at the same height in every step."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from test_demo_layout import declarations_for
from test_user_journey import running_app

ROOT = Path(__file__).resolve().parents[1]
DEMO_CSS = ROOT / "src" / "lifescape" / "static" / "demo.css"


def test_bui_2772_path_step_grid_packs_rows_at_top() -> None:
    css = DEMO_CSS.read_text(encoding="utf-8")
    step = declarations_for(css, ".path-steps li")
    assert step["display"] == "grid"
    assert step.get("align-content") == "start", ".path-steps li rows stretch to fill the step"


@pytest.mark.parametrize("width", [1101, 1606, 1920])
def test_bui_2772_rendered_path_step_text_does_not_drift(tmp_path: Path, width: int) -> None:
    with (
        running_app(tmp_path / "output", hosted_demo=True) as url,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 1000})
        page.goto(f"{url}/demo")
        steps = page.evaluate(
            """() => [...document.querySelectorAll('.path-steps li')].map(item => {
                const box = item.getBoundingClientRect();
                const style = getComputedStyle(item);
                const top = box.top + parseFloat(style.paddingTop);
                return {
                    height: box.height,
                    heading: item.querySelector('strong').getBoundingClientRect().top - top,
                    body: item.querySelector('span').getBoundingClientRect().top - top,
                };
            })"""
        )
        browser.close()
    assert len(steps) == 3
    heights = [step["height"] for step in steps]
    assert max(heights) - min(heights) < 1, "steps no longer share one row height"
    first = steps[0]
    for index, step in enumerate(steps[1:], start=2):
        assert step["heading"] == pytest.approx(first["heading"], abs=1), (
            f"step {index} heading drifts at {width}px"
        )
        assert step["body"] == pytest.approx(first["body"], abs=1), (
            f"step {index} body text drifts at {width}px: {step['body']} vs {first['body']}"
        )
