"""Skills over MCP: the server serves the plugin's own skill through the Skills extension.

Spec: https://modelcontextprotocol.io/extensions/skills/overview. The skill the plugin ships
(``skills/lifescape/SKILL.md``) is the single source; the server serves those exact bytes.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp_types import Request, Result
from pydantic import ConfigDict

from lifescape.mcp_server import create_server
from lifescape.mcp_skills import EXTENSION_ID, GetSkillParams, SkillsExtension, _load_skill

REPOSITORY = Path(__file__).resolve().parents[1]
SKILL = REPOSITORY / "skills" / "lifescape" / "SKILL.md"
URI = "skill://lifescape/SKILL.md"


class _Raw(Result):
    model_config = ConfigDict(extra="allow")


async def _call(client: Client, method: str, uri: str | None = None) -> Any:
    params = GetSkillParams(uri=uri) if uri is not None else None
    request = Request(method=method, params=params)  # type: ignore[call-arg]
    result = await client.session.send_request(request, _Raw)  # type: ignore[arg-type]
    return result.model_dump(by_alias=True)


def _run[T](body: Any, tmp_path: Path) -> T:
    async def main() -> T:
        async with Client(create_server(output_dir=tmp_path), raise_exceptions=False) as client:
            return await body(client)  # type: ignore[no-any-return]

    return anyio.run(main)


def test_server_declares_the_skills_extension_and_resources(tmp_path: Path) -> None:
    async def body(client: Client) -> Any:
        return client.server_capabilities

    capabilities = _run(body, tmp_path)
    assert EXTENSION_ID in (capabilities.extensions or {})
    assert capabilities.resources is not None


def test_skills_list_returns_the_plugin_skill_with_digest(tmp_path: Path) -> None:
    async def body(client: Client) -> Any:
        return await _call(client, "skills/list")

    result = _run(body, tmp_path)
    assert result["resultType"] == "complete"
    assert result["cacheScope"] == "public"
    assert result["ttlMs"] > 0
    (skill,) = result["skills"]
    assert skill["uri"] == URI
    assert skill["frontmatter"]["name"] == "lifescape"
    assert skill["frontmatter"]["description"]
    raw = SKILL.read_bytes()
    assert skill["resources"] == [
        {"uri": URI, "digest": "sha256:" + hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    ]


def test_skills_get_matches_the_listing_entry(tmp_path: Path) -> None:
    async def body(client: Client) -> tuple[Any, Any]:
        return await _call(client, "skills/list"), await _call(client, "skills/get", URI)

    listed, got = _run(body, tmp_path)
    assert got["resultType"] == "complete"
    assert got["skill"] == listed["skills"][0]


def test_skills_get_unknown_uri_is_invalid_params(tmp_path: Path) -> None:
    async def body(client: Client) -> int:
        try:
            await _call(client, "skills/get", "skill://nope/SKILL.md")
        except MCPError as exc:
            return exc.error.code
        return 0

    assert _run(body, tmp_path) == -32602


def test_skill_md_resource_is_byte_identical_to_the_plugin_file(tmp_path: Path) -> None:
    async def body(client: Client) -> Any:
        return await client.read_resource(URI)

    result = _run(body, tmp_path)
    (content,) = result.contents
    assert content.text == SKILL.read_text(encoding="utf-8")  # type: ignore[union-attr]
    assert content.mime_type == "text/markdown"


def test_extension_serves_every_file_of_a_skill(tmp_path: Path) -> None:
    skill_dir = tmp_path / "demo"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: demo\ndescription: A demo.\n---\nBody\n")
    (skill_dir / "references" / "NOTES.md").write_text("notes\n")
    skill = _load_skill(skill_dir)
    extension = SkillsExtension([skill])
    assert [r.resource.uri for r in extension.resources()] == [  # type: ignore[attr-defined]
        "skill://demo/SKILL.md",
        "skill://demo/references/NOTES.md",
    ]
    entry = skill.entry()
    assert [f["uri"] for f in entry["resources"]] == [
        "skill://demo/SKILL.md",
        "skill://demo/references/NOTES.md",
    ]
    assert entry["resources"][1]["size"] == len(b"notes\n")


@pytest.mark.parametrize(
    "text",
    ["no frontmatter\n", "---\nname: other\ndescription: x\n---\n", "---\nname: demo\n---\n"],
)
def test_a_skill_with_bad_frontmatter_is_refused(tmp_path: Path, text: str) -> None:
    skill_dir = tmp_path / "demo"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(text)
    with pytest.raises(ValueError):
        _load_skill(skill_dir)
