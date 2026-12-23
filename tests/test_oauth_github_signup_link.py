"""BUI-2608: with signup open, GitHub's sign-in page also offers to create an account."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import anyio
import pytest
from test_oauth import CLAUDE_CALLBACK, _authorize, _query, _register
from test_oauth_open_signup import ENV, OPEN_ENV, OWNER, _http, _owner_app


@pytest.mark.parametrize(
    ("env", "allow"), [(OPEN_ENV, "true"), (ENV, "false")], ids=["open", "owner-only"]
)
def test_bui_2608_github_account_creation_follows_signup(
    tmp_path: Path, env: Mapping[str, str], allow: str
) -> None:
    async def main() -> str:
        async with _http(_owner_app(tmp_path, OWNER, env)) as client:
            registered = await _register(client)
            response = await _authorize(client, registered["client_id"], CLAUDE_CALLBACK)
            assert response.status_code == 302, response.text
            return str(response.headers["location"])

    location = anyio.run(main)

    assert location.startswith("https://github.com/login/oauth/authorize?")
    assert _query(location)["allow_signup"] == allow
