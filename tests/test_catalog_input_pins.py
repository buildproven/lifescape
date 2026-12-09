"""The catalog rebuild fetches each input as the manifest pins it (BUI-2429, PRD FR4, FR5).

REQ-CAT-5: when the pinned URL of an input fails (the CMS hospital file URL now returns HTTP 404),
the builder fetches the same file from its archived mirror, and keeps it only when its SHA-256 is
the one the manifest pins.
REQ-CAT-6: a cached or downloaded input whose SHA-256 differs from the manifest stops the build,
naming the input URL, the file, and both digests; a mirror never changes the recorded URL.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_place_catalog.py"
spec = importlib.util.spec_from_file_location("build_place_catalog_input_pins", SCRIPT)
assert spec and spec.loader
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

CSV = b'"Facility ID","Facility Name"\n"340001","TESTVILLE GENERAL"\n'
DIGEST = hashlib.sha256(CSV).hexdigest()
COMMITTED_MANIFEST = ROOT / "src/lifescape/data/place-catalog.manifest.json"


class Response:
    def __init__(self, body: bytes, encoding: str = "") -> None:
        self.body = body
        self.headers = Message()
        if encoding:
            self.headers["Content-Encoding"] = encoding

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class Network:
    """``urlopen`` answering from a table; a URL not in it is HTTP 404."""

    def __init__(self, answers: dict[str, Response]) -> None:
        self.answers = answers
        self.requested: list[str] = []

    def __call__(self, url: str, *args: Any, **kwargs: Any) -> Response:
        self.requested.append(url)
        if url not in self.answers:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        return self.answers[url]


@pytest.fixture
def mirror() -> str:
    """The archived mirror of the pinned CMS hospital URL."""
    (archived,) = build.INPUT_MIRRORS[build.CMS_HOSPITAL_URL]
    assert isinstance(archived, str)
    return archived


def _serve(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Response]) -> Network:
    network = Network(answers)
    monkeypatch.setattr(urllib.request, "urlopen", network)
    return network


def test_req_cat_5_pinned_cms_url_404_falls_back_to_the_archived_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirror: str
) -> None:
    # The archive serves the file with Content-Encoding: gzip, as the original server did.
    network = _serve(monkeypatch, {mirror: Response(gzip.compress(CSV), "gzip")})
    destination = tmp_path / "cms.csv"

    data = build.fetch(build.CMS_HOSPITAL_URL, destination, DIGEST)

    assert data == CSV
    assert destination.read_bytes() == CSV
    assert network.requested == [build.CMS_HOSPITAL_URL, mirror]


def test_req_cat_5_the_mirror_is_an_archived_copy_of_the_exact_pinned_url(mirror: str) -> None:
    assert mirror.startswith("https://web.archive.org/web/")
    assert mirror.endswith(f"id_/{build.CMS_HOSPITAL_URL}")  # raw bytes, no archive banner


def test_req_cat_5_the_committed_manifest_still_records_the_cms_url() -> None:
    manifest = json.loads(COMMITTED_MANIFEST.read_text(encoding="utf-8"))

    assert manifest["inputs"]["cms_hospitals"]["url"] == build.CMS_HOSPITAL_URL
    pinned = manifest["inputs"]["cms_hospitals"]["sha256"]
    assert build.pinned_digests(COMMITTED_MANIFEST)[build.CMS_HOSPITAL_URL] == pinned


def test_req_cat_5_the_pinned_url_is_used_first_when_it_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirror: str
) -> None:
    network = _serve(monkeypatch, {build.CMS_HOSPITAL_URL: Response(CSV)})

    assert build.fetch(build.CMS_HOSPITAL_URL, tmp_path / "cms.csv", DIGEST) == CSV
    assert network.requested == [build.CMS_HOSPITAL_URL]


def test_req_cat_6_a_mirror_with_other_bytes_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirror: str
) -> None:
    changed = CSV.replace(b"GENERAL", b"REGIONAL")
    _serve(monkeypatch, {mirror: Response(changed)})
    destination = tmp_path / "cms.csv"

    with pytest.raises(SystemExit) as raised:
        build.fetch(build.CMS_HOSPITAL_URL, destination, DIGEST)

    message = str(raised.value.code)
    assert build.CMS_HOSPITAL_URL in message
    assert "404" in message
    assert hashlib.sha256(changed).hexdigest() in message
    assert DIGEST in message
    assert not destination.exists()


def test_req_cat_6_every_source_failing_names_each_url_and_its_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirror: str
) -> None:
    _serve(monkeypatch, {})

    with pytest.raises(SystemExit) as raised:
        build.fetch(build.CMS_HOSPITAL_URL, tmp_path / "cms.csv", DIGEST)

    message = str(raised.value.code)
    assert message.count("404") == 2
    assert mirror in message
    assert str(tmp_path / "cms.csv") in message


def test_req_cat_6_an_unsupported_content_encoding_is_a_failure_not_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirror: str
) -> None:
    _serve(monkeypatch, {build.CMS_HOSPITAL_URL: Response(b"\x00", "br"), mirror: Response(CSV)})

    assert build.fetch(build.CMS_HOSPITAL_URL, tmp_path / "cms.csv", DIGEST) == CSV


def test_req_cat_6_a_truncated_gzip_body_is_a_failure_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirror: str
) -> None:
    truncated = gzip.compress(CSV)[:-12]
    _serve(monkeypatch, {mirror: Response(truncated, "gzip")})

    with pytest.raises(SystemExit) as raised:
        build.fetch(build.CMS_HOSPITAL_URL, tmp_path / "cms.csv", DIGEST)

    assert mirror in str(raised.value.code)
    assert not (tmp_path / "cms.csv").exists()


def test_req_cat_6_a_cached_input_with_another_digest_stops_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = _serve(monkeypatch, {build.CMS_HOSPITAL_URL: Response(CSV)})
    destination = tmp_path / "cms.csv"
    stale = CSV + b'"340002","TESTVILLE EAST"\n'
    destination.write_bytes(stale)

    with pytest.raises(SystemExit) as raised:
        build.fetch(build.CMS_HOSPITAL_URL, destination, DIGEST)

    message = str(raised.value.code)
    assert str(destination) in message
    assert build.CMS_HOSPITAL_URL in message
    assert hashlib.sha256(stale).hexdigest() in message
    assert DIGEST in message
    assert destination.read_bytes() == stale  # never silently replaced
    assert network.requested == []


def test_req_cat_6_a_cached_input_with_the_pinned_digest_is_read_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = _serve(monkeypatch, {})
    destination = tmp_path / "cms.csv"
    destination.write_bytes(CSV)

    assert build.fetch(build.CMS_HOSPITAL_URL, destination, DIGEST) == CSV
    assert network.requested == []


def test_req_cat_6_an_input_with_no_pin_is_kept_as_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://example.test/new-input.csv"
    _serve(monkeypatch, {url: Response(CSV)})

    assert build.fetch(url, tmp_path / "new.csv") == CSV


def test_req_cat_6_pins_are_read_from_the_manifest_and_absent_before_the_first_build(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "manifest.json"
    assert build.pinned_digests(manifest) == {}

    manifest.write_text(json.dumps({"inputs": {"cms": {"url": "u", "sha256": "d"}}}), "utf-8")
    assert build.pinned_digests(manifest) == {"u": "d"}


def test_req_cat_6_build_checks_each_cached_input_against_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    gazetteer = cache / "2024_Gaz_place_national.zip"
    gazetteer.write_bytes(b"not the pinned gazetteer")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"inputs": {"gazetteer": {"url": build.GAZETTEER_URL, "sha256": DIGEST}}}),
        "utf-8",
    )
    monkeypatch.setattr(build, "CACHE", cache)
    monkeypatch.setattr(build, "MANIFEST_PATH", manifest)
    _serve(monkeypatch, {})

    with pytest.raises(SystemExit) as raised:
        build.build()

    assert str(gazetteer) in str(raised.value.code)
    assert DIGEST in str(raised.value.code)
