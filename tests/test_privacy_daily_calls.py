"""BUI-2774: the privacy page lists the daily tool-call counts the hosted server keeps."""

from __future__ import annotations

from pathlib import Path

from test_delete_my_data import _privacy

from lifescape.store_db import METADATA


def _stored(tmp_path: Path) -> str:
    text = _privacy(tmp_path)
    return text[text.index("What the hosted server stores") : text.index("Who can sign in")]


def test_bui_2774_privacy_lists_the_per_user_daily_counts(tmp_path: Path) -> None:
    stored = _stored(tmp_path)

    assert "daily_tool_calls" in stored
    assert "UTC day" in stored
    assert "once a day" in stored


def test_bui_2774_privacy_names_every_table_the_hosted_server_keeps(tmp_path: Path) -> None:
    stored = _stored(tmp_path)

    assert [name for name in METADATA.tables if name not in stored] == []
