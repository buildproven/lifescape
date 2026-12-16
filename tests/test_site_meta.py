"""Every public page has social previews, tab and home-screen icons, and a copyright line.

REQ-META-1: each hosted HTML page (landing, demo, privacy) names a canonical URL, Open Graph and
X (Twitter) card tags, and a 1200 x 630 JPEG preview image the site serves.
REQ-META-2: the icons and web manifest the pages name are served at the site root.
REQ-META-3: each hosted page and the sign-in error page show "© 2026 BuildProven. All rights
reserved." in the footer.
"""

from __future__ import annotations

import json
import struct
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lifescape.oauth import _error_page
from lifescape.web import create_app

ORIGIN = "https://lifescape.buildproven.ai"
PAGES = ("/", "/demo", "/privacy")
COPYRIGHT = "© 2026 BuildProven. All rights reserved."


class _Head(HTMLParser):
    """Collect meta tags, link tags, and footer text."""

    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, str] = {}
        self.links: list[tuple[str, str]] = []
        self.footer_text: list[str] = []
        self._footer_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "meta":
            key = values.get("property") or values.get("name")
            if key:
                self.meta.setdefault(key, values.get("content", ""))
        elif tag == "link":
            self.links.append((values.get("rel", ""), values.get("href", "")))
        elif tag == "footer":
            self._footer_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "footer":
            self._footer_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._footer_depth:
            self.footer_text.append(data)


def _parse(text: str) -> _Head:
    parser = _Head()
    parser.feed(text)
    return parser


def _jpeg_size(data: bytes) -> tuple[int, int]:
    assert data[:2] == b"\xff\xd8", "not a JPEG"
    offset = 2
    while offset + 9 < len(data):
        marker = data[offset + 1]
        if 0xC0 <= marker <= 0xC3:
            height, width = struct.unpack(">HH", data[offset + 5 : offset + 9])
            return width, height
        (length,) = struct.unpack(">H", data[offset + 2 : offset + 4])
        offset += 2 + length
    raise AssertionError("JPEG has no SOF marker")


def _ico_sizes(data: bytes) -> set[int]:
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1), "not an ICO file"
    return {data[6 + 16 * index] or 256 for index in range(count)}


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "output", hosted_demo=True), base_url=ORIGIN)


@pytest.mark.parametrize("path", PAGES)
def test_req_meta_1_page_has_open_graph_and_x_card_tags(client: TestClient, path: str) -> None:
    page = client.get(path)
    assert page.status_code == 200
    head = _parse(page.text)
    meta = head.meta
    assert ("canonical", f"{ORIGIN}{path}") in head.links
    assert meta["og:url"] == f"{ORIGIN}{path}"
    assert meta["og:site_name"] == "Lifescape"
    assert meta["og:type"] == "website"
    for key in ("og:title", "og:description", "og:image:alt", "twitter:title"):
        assert meta.get(key, "").strip(), key
    assert meta["twitter:description"] == meta["og:description"]
    assert meta["twitter:card"] == "summary_large_image"
    assert meta["twitter:image"] == meta["og:image"]
    assert (meta["og:image:width"], meta["og:image:height"]) == ("1200", "630")
    image_url = meta["og:image"]
    assert image_url.startswith(f"{ORIGIN}/"), image_url
    image = client.get(image_url.removeprefix(ORIGIN))
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/jpeg"
    assert _jpeg_size(image.content) == (1200, 630)
    assert meta.get("theme-color", "").startswith("#")


@pytest.mark.parametrize("path", PAGES)
def test_req_meta_2_page_icons_and_manifest_are_served(client: TestClient, path: str) -> None:
    links = _parse(client.get(path).text).links
    rels = {rel for rel, _ in links}
    assert {"icon", "apple-touch-icon", "manifest"} <= rels
    for rel, href in links:
        if rel in {"icon", "apple-touch-icon", "manifest"}:
            assert href.startswith("/"), href
            assert client.get(href).status_code == 200, href
    icons = [href for rel, href in links if rel == "icon"]
    assert "/favicon.ico" in icons and "/favicon.svg" in icons


def test_req_meta_2_root_icons_have_the_right_sizes(client: TestClient) -> None:
    ico = client.get("/favicon.ico")
    assert ico.status_code == 200
    assert _ico_sizes(ico.content) >= {16, 32, 48}
    svg = client.get("/favicon.svg")
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in svg.text
    assert _png_size(client.get("/apple-touch-icon.png").content) == (180, 180)
    assert _png_size(client.get("/icon-512.png").content) == (512, 512)
    manifest = json.loads(client.get("/site.webmanifest").text)
    assert manifest["name"] == "Lifescape"
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).status_code == 200, icon["src"]


@pytest.mark.parametrize("path", PAGES)
def test_req_meta_3_page_footer_shows_the_copyright(client: TestClient, path: str) -> None:
    footer = " ".join(" ".join(_parse(client.get(path).text).footer_text).split())
    assert COPYRIGHT in footer


def test_req_meta_3_sign_in_error_page_has_icons_and_copyright() -> None:
    page = _error_page(400, "Sign-in refused", "invalid_request: bad state.")
    head = _parse(bytes(page.body).decode())
    assert ("icon", "/favicon.ico") in head.links
    assert COPYRIGHT in "".join(head.footer_text)
    assert "img-src 'self'" in page.headers["content-security-policy"]
