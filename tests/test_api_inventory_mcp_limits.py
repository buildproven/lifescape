"""`docs/api-inventory.md` documents the hosted `/api/mcp` limits (BUI-2813, from BUI-2337).

The numbers come from the code, so the row fails this test when a limit changes and the
inventory does not.
"""

from __future__ import annotations

from pathlib import Path

from mcp_types import REQUEST_TIMEOUT

from lifescape.mcp_http import MCP_PATH, REQUEST_BUDGET_SECONDS
from lifescape.mcp_server import OUTBOUND_TIMEOUT_SECONDS

INVENTORY = Path(__file__).resolve().parents[1] / "docs" / "api-inventory.md"


def _mcp_row() -> str:
    rows = [
        line
        for line in INVENTORY.read_text(encoding="utf-8").splitlines()
        if line.startswith(f"| `{MCP_PATH}` |")
    ]
    assert len(rows) == 1, f"expected one {MCP_PATH} row, found {len(rows)}"
    return rows[0]


def test_mcp_row_keeps_the_bearer_challenge() -> None:
    row = _mcp_row()
    assert "Bearer access token required" in row
    assert "401 with a `resource_metadata` challenge" in row


def test_mcp_row_documents_the_signed_in_get_405() -> None:
    assert "A signed-in GET answers 405 (`Allow: POST`)" in _mcp_row()


def test_mcp_row_documents_the_request_budget_and_its_error_code() -> None:
    row = _mcp_row()
    assert f"Each request answers within {REQUEST_BUDGET_SECONDS:g} s" in row
    assert f"JSON-RPC error {REQUEST_TIMEOUT} names the method" in row


def test_mcp_row_documents_the_fetch_live_evidence_outbound_limit() -> None:
    row = _mcp_row()
    assert (
        f"`fetch_live_evidence` stops its public-data calls at {OUTBOUND_TIMEOUT_SECONDS:g} s"
        in row
    )
    assert "names the API" in row
    assert "BUI-2337" in row


def test_outbound_limit_stays_below_the_request_budget() -> None:
    # The documented order: a slow API is named before the request budget cuts the call.
    assert OUTBOUND_TIMEOUT_SECONDS < REQUEST_BUDGET_SECONDS
