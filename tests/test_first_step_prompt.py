"""The first step says what to do before the page script has run."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from lifescape.web import create_app

STATIC = Path(__file__).parents[1] / "src" / "lifescape" / "static"


def test_first_step_prompt_is_in_the_page_the_server_sends(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "output"), base_url="http://127.0.0.1") as client:
        html = client.get("/").text

    summary = re.search(r'<p[^>]*id="target-summary"[^>]*>(.*?)</p>', html, re.DOTALL)
    assert summary is not None
    prompt = summary.group(1).strip()
    assert prompt == "Pick a town you like or a style above to begin."
    # The script writes the same words, so the prompt never changes under the reader.
    assert f'"{prompt}"' in (STATIC / "app.js").read_text(encoding="utf-8")
