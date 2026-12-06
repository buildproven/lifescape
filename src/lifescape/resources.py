"""Access packaged benchmark and configuration assets in wheels and editable checkouts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from importlib import resources
from pathlib import Path


@contextmanager
def bundled_benchmark() -> Iterator[tuple[Path, Path]]:
    """Yield the benchmark evidence and configuration as filesystem paths."""
    package_root = resources.files("lifescape").joinpath("resources")
    package_evidence = package_root.joinpath("benchmark-evidence.csv")
    package_config = package_root.joinpath("config")
    if package_evidence.is_file() and package_config.is_dir():
        with ExitStack() as stack:
            evidence = stack.enter_context(resources.as_file(package_evidence))
            config = stack.enter_context(resources.as_file(package_config))
            yield evidence, config
        return

    repository = Path(__file__).resolve().parents[2]
    evidence = repository / "data/benchmarks/evidence.csv"
    config = repository / "config"
    if not evidence.is_file() or not config.is_dir():
        raise FileNotFoundError("packaged benchmark resources are unavailable")
    yield evidence, config


@contextmanager
def bundled_config() -> Iterator[Path]:
    """Yield the packaged configuration directory as a filesystem path."""
    package_config = resources.files("lifescape").joinpath("resources", "config")
    if package_config.is_dir():
        with resources.as_file(package_config) as config:
            yield config
        return

    config = Path(__file__).resolve().parents[2] / "config"
    if not config.is_dir():
        raise FileNotFoundError("packaged configuration resources are unavailable")
    yield config


@contextmanager
def bundled_skills() -> Iterator[Path]:
    """Yield the directory holding the plugin's skills, one subdirectory per skill.

    The wheel force-includes ``skills/`` so the hosted server serves the very files the plugin
    ships (BUI-2237 single source of truth).
    """
    package_skills = resources.files("lifescape").joinpath("resources", "skills")
    if package_skills.is_dir():
        with resources.as_file(package_skills) as skills:
            yield skills
        return

    skills = Path(__file__).resolve().parents[2] / "skills"
    if not skills.is_dir():
        raise FileNotFoundError("packaged skill resources are unavailable")
    yield skills
