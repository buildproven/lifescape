"""Serve the plugin's skills over MCP (Skills extension ``io.modelcontextprotocol/skills``).

The skill files are the ones the Claude plugin ships (``skills/``), read once at start-up, so a
client that connects to the server sees ``lifescape:<skill>`` without installing the plugin.
Spec: https://modelcontextprotocol.io/extensions/skills/overview (beta, protocol 2026-07-28).
Each file is a ``skill://<name>/<file>`` resource; ``skills/list`` and ``skills/get`` return the
entry with the frontmatter and the SHA-256 digest and size of every file.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from mcp.server.context import HandlerResult, ServerRequestContext
from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp_types import PaginatedRequestParams, RequestParams

from lifescape.resources import bundled_skills

EXTENSION_ID = "io.modelcontextprotocol/skills"
SKILL_VERSIONS = frozenset({"2026-07-28"})
TTL_MS = 300_000
INVALID_PARAMS = -32602
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_MIME = {".md": "text/markdown"}


class GetSkillParams(RequestParams):
    """``skills/get`` params: the URI of a skill's SKILL.md."""

    uri: str


@dataclass(frozen=True)
class _SkillFile:
    uri: str
    text: str
    mime_type: str

    @property
    def raw(self) -> bytes:
        return self.text.encode("utf-8")

    def entry(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "digest": "sha256:" + hashlib.sha256(self.raw).hexdigest(),
            "size": len(self.raw),
        }


@dataclass(frozen=True)
class _Skill:
    name: str
    frontmatter: dict[str, Any]
    files: tuple[_SkillFile, ...]

    @property
    def uri(self) -> str:
        return f"skill://{self.name}/SKILL.md"

    def entry(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "frontmatter": self.frontmatter,
            "resources": [file.entry() for file in self.files],
        }


def _load_skill(directory: Path) -> _Skill:
    name = directory.name
    files: list[_SkillFile] = []
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        relative = path.relative_to(directory).as_posix()
        files.append(
            _SkillFile(
                uri=f"skill://{name}/{relative}",
                text=path.read_text(encoding="utf-8"),
                mime_type=_MIME.get(path.suffix, "text/plain"),
            )
        )
    skill_md = next((f for f in files if f.uri == f"skill://{name}/SKILL.md"), None)
    if skill_md is None:
        raise ValueError(f"skill {name!r} has no SKILL.md")
    match = _FRONTMATTER.match(skill_md.text)
    frontmatter = yaml.safe_load(match.group(1)) if match else None
    if not isinstance(frontmatter, dict) or frontmatter.get("name") != name:
        raise ValueError(f"skill {name!r}: SKILL.md frontmatter name must equal its directory")
    if not frontmatter.get("description"):
        raise ValueError(f"skill {name!r}: SKILL.md frontmatter needs a description")
    return _Skill(name=name, frontmatter=frontmatter, files=tuple(files))


def load_skills() -> tuple[_Skill, ...]:
    """Read every bundled skill; the skill name is its directory name."""
    with bundled_skills() as root:
        return tuple(
            _load_skill(path)
            for path in sorted(root.iterdir())
            if path.is_dir() and not path.name.startswith((".", "__"))
        )


def _description(skill: _Skill, file: _SkillFile) -> str | None:
    return str(skill.frontmatter["description"]) if file.uri == skill.uri else None


class SkillsExtension(Extension):
    """Advertise the Skills extension and answer ``skills/list`` and ``skills/get``."""

    identifier = EXTENSION_ID

    def __init__(self, skills: Sequence[_Skill] | None = None) -> None:
        self._skills = tuple(load_skills() if skills is None else skills)
        self._by_uri = {skill.uri: skill for skill in self._skills}

    def resources(self) -> Sequence[ResourceBinding]:
        return [
            ResourceBinding(
                TextResource(
                    uri=file.uri,
                    name=skill.name if file.uri == skill.uri else file.uri,
                    description=str(skill.frontmatter["description"])
                    if file.uri == skill.uri
                    else None,
                    mime_type=file.mime_type,
                    text=file.text,
                )
            )
            for skill in self._skills
            for file in skill.files
        ]

    def methods(self) -> Sequence[MethodBinding]:
        return [
            MethodBinding("skills/list", PaginatedRequestParams, self._list, SKILL_VERSIONS),
            MethodBinding("skills/get", GetSkillParams, self._get, SKILL_VERSIONS),
        ]

    async def _list(self, ctx: ServerRequestContext[Any, Any], params: Any) -> HandlerResult:
        # The whole catalog is one page: a skill's file set is never split across pages.
        return {
            "resultType": "complete",
            "skills": [skill.entry() for skill in self._skills],
            "ttlMs": TTL_MS,
            "cacheScope": "public",
        }

    async def _get(
        self, ctx: ServerRequestContext[Any, Any], params: GetSkillParams
    ) -> HandlerResult:
        skill = self._by_uri.get(params.uri)
        if skill is None:
            raise MCPError(code=INVALID_PARAMS, message="Unknown skill", data={"uri": params.uri})
        return {
            "resultType": "complete",
            "skill": skill.entry(),
            "ttlMs": TTL_MS,
            "cacheScope": "public",
        }
