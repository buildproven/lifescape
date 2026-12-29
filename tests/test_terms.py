"""The hosted site has terms of use, and every public page links them.

REQ-TERMS-1: ``/terms`` names the operating company, says Lifescape is research help and not advice,
disclaims warranties and limits liability.
REQ-TERMS-2: every public page links the terms and the privacy policy in its footer.
REQ-TERMS-3: the local app has no hosted terms page.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lifescape.web import PUBLIC_PAGES, create_app

ORIGIN = "https://lifescape.buildproven.ai"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "output", hosted_demo=True), base_url=ORIGIN)


def test_req_terms_1_terms_carry_the_disclaimers(client: TestClient) -> None:
    page = client.get("/terms")
    assert page.status_code == 200
    text = " ".join(re.sub(r"<[^>]+>", " ", page.text).split())
    for phrase in (
        "Vibe Build Lab LLC, trading as BuildProven",
        "It is not financial, tax, legal, medical, insurance or real estate advice",
        "without warranties of any kind",
        "not liable for any loss or damage",
        "The demo uses invented evidence",
        "State of Wyoming",
    ):
        assert phrase in text, phrase
    assert '<link rel="canonical" href="https://lifescape.buildproven.ai/terms" />' in page.text


@pytest.mark.parametrize("path", sorted(PUBLIC_PAGES))
def test_req_terms_2_every_public_page_links_the_legal_pages(client: TestClient, path: str) -> None:
    page = client.get(path).text
    footer = page[page.rindex("<footer") :]
    assert 'href="/terms"' in footer
    assert 'href="/privacy"' in footer


def test_req_terms_3_local_app_has_no_hosted_terms(tmp_path: Path) -> None:
    local = TestClient(create_app(tmp_path / "output"), base_url="http://127.0.0.1")
    assert local.get("/terms").status_code == 404
