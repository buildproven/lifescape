from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def _write_executable(path: Path, contents: str) -> None:
    path.write_text(contents, encoding="utf-8")
    path.chmod(0o755)


def test_bui_2491_requirement_mcpb_install_ignores_repository_node_engine(
    tmp_path: Path,
) -> None:
    repository = Path(__file__).resolve().parents[1]
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    shutil.copy2(repository / "Makefile", workspace / "Makefile")
    (workspace / "package.json").touch()
    (workspace / "package-lock.json").touch()
    (workspace / "skills/towns").mkdir(parents=True)

    trace = tmp_path / "npm-invocations"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "npm",
        """#!/bin/sh
printf '%s\t%s\n' "${npm_config_engine_strict-}" "$*" >> "$MCPB_INVOCATIONS"
""",
    )
    _write_executable(fake_bin / "zip", "#!/bin/sh\nexit 0\n")

    environment = os.environ.copy()
    environment["PATH"] = f"{fake_bin}{os.pathsep}{environment['PATH']}"
    environment["MCPB_INVOCATIONS"] = str(trace)
    environment["npm_config_engine_strict"] = "true"

    subprocess.run(["make", "mcpb"], cwd=workspace, env=environment, check=True)

    assert trace.read_text(encoding="utf-8").splitlines() == [
        "false\tci --ignore-scripts --no-audit --no-fund",
        "true\trun --silent mcpb",
    ]
