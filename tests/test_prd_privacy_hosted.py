"""BUI-2811: the PRD NFR Privacy covers the hosted MCP store.

REQ-PRD-PRIV-1: the PRD NFR Privacy keeps the local rule for the local app and amends it to name
the hosted MCP server's store: research packets and run report indexes in the deployment owner's
own database, under the signed-in user's GitHub account ID, removed by ``delete_my_data``.
REQ-PRD-PRIV-2: the names the amendment uses match the code and the hosted privacy page, and the
traceability row still quotes the PRD's first words. Behavior is unchanged: this is a docs check.
"""

from __future__ import annotations

from pathlib import Path

from test_traceability import MATRIX, PREFIX_WORDS, matrix_rows, normalize, prd_requirements

REPOSITORY = Path(__file__).resolve().parents[1]
ROW = "NFR Privacy"
STORE = REPOSITORY / "src/lifescape/store_db.py"
SERVER = REPOSITORY / "src/lifescape/mcp_server.py"
PRIVACY_PAGE = REPOSITORY / "src/lifescape/templates/privacy.html"


def _privacy() -> str:
    return prd_requirements()[ROW]


def test_req_prd_priv_1_the_local_rule_still_holds_for_the_local_app() -> None:
    text = _privacy()
    assert text.startswith("Search profiles and user decisions remain local.")
    assert "No profile content leaves the device" in text
    assert "the local app (browser state and the local files)" in text


def test_req_prd_priv_1_the_amendment_names_the_hosted_store() -> None:
    text = _privacy()
    assert "Amendment (BUI-2811):" in text
    assert "hosted MCP server" in text
    assert "research packets" in text
    assert "run report indexes" in text
    assert "deployment owner's own database" in text
    assert "GitHub account ID" in text
    assert "delete_my_data" in text


def test_req_prd_priv_1_the_hosted_exception_needs_the_user_to_connect() -> None:
    text = _privacy()
    assert "only when the user connects to it and signs in with GitHub" in text
    assert "reads and writes only the signed-in user's records" in text


def test_req_prd_priv_2_the_amendment_matches_the_code() -> None:
    store = STORE.read_text(encoding="utf-8")
    assert 'PACKETS_TABLE = "research_packets"' in store
    assert 'RUN_INDEXES_TABLE = "run_report_indexes"' in store
    assert '"daily_tool_calls"' in store
    assert "def _delete_my_data_tool(" in SERVER.read_text(encoding="utf-8")


def test_req_prd_priv_2_the_amendment_matches_the_privacy_page() -> None:
    page = normalize(PRIVACY_PAGE.read_text(encoding="utf-8"))
    for phrase in (
        "research packets and run report indexes in the deployment owner's own database",
        "stored under your GitHub account ID",
        "does not sell, share, or analyze",
        "delete_my_data",
    ):
        assert phrase in page, phrase


def test_req_prd_priv_2_the_matrix_still_quotes_the_prd_prefix() -> None:
    prefix = " ".join(_privacy().split()[:PREFIX_WORDS]).rstrip(".")
    assert normalize(matrix_rows()[ROW][1]).rstrip(".") == prefix


def test_req_prd_priv_2_the_field_notes_record_the_amendment() -> None:
    notes = MATRIX.read_text(encoding="utf-8").split("## Field notes")[1]
    paragraph = " ".join(notes.split("- NFR Privacy, hosted")[1].split("\n- ")[0].split())
    assert "BUI-2811 amends the PRD NFR Privacy" in paragraph
    assert "tests/test_prd_privacy_hosted.py" in paragraph
