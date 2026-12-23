"""REQ-FOOT-3: the landing page footer links the email sign-up, tagged as from Lifescape."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from lifescape.web import create_app


def test_req_foot_3_landing_footer_links_the_email_sign_up(tmp_path: Path) -> None:
    with TestClient(
        create_app(tmp_path / "output", hosted_demo=True),
        base_url="https://lifescape.buildproven.ai",
    ) as client:
        footer = client.get("/").text.split("<footer", 1)[1]
    assert "https://buildproven.ai/subscribe?utm_source=lifescape&amp;utm_medium=site" in footer
    assert "Email updates" in footer
