"""International names are research leads, never evidence or rankings."""

from pathlib import Path

from test_mcp_server import _call, _ok, _text


def test_international_leads_are_reachable_through_the_stable_door(tmp_path: Path) -> None:
    direct = _ok(_call(tmp_path, "international_leads", {"country": " portugal "}))
    via_door = _ok(
        _call(
            tmp_path,
            "run_tool",
            {"tool": "international_leads", "arguments": {"country": " portugal "}},
        )
    )
    assert direct == via_door
    assert {lead["name"] for lead in direct["leads"]} == {"Algarve", "Lisbon", "Porto"}
    assert "unverified" in direct["status"]
    assert "U.S. places only" in direct["limitations"]
    assert all(set(lead) == {"name", "country"} for lead in direct["leads"])


def test_international_leads_handle_all_unknown_and_blank(tmp_path: Path) -> None:
    all_leads = _ok(_call(tmp_path, "international_leads", {"country": "all"}))["leads"]
    assert len(all_leads) == 19
    assert _ok(_call(tmp_path, "international_leads", {"country": "unknown"}))["leads"] == []
    result = _call(
        tmp_path, "run_tool", {"tool": "international_leads", "arguments": {"country": " "}}
    )
    assert result.is_error
    assert "country must be" in _text(result)
