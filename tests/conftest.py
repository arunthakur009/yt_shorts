"""Shared test fixtures using isolated temporary directories and SQLite databases."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from studio.config import StudioPaths
from studio.project import ProjectEngine

REPO_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


@pytest.fixture()
def isolated_paths(tmp_path: Path) -> StudioPaths:
    """Create a completely isolated workspace under pytest's tmp_path."""
    templates_dst = tmp_path / "templates"
    shutil.copytree(REPO_TEMPLATES_DIR, templates_dst)
    paths = StudioPaths.resolve(base_dir=tmp_path)
    paths.ensure_runtime_dirs()
    return paths


@pytest.fixture()
def engine(isolated_paths: StudioPaths) -> ProjectEngine:
    """Return a ProjectEngine bound to the isolated temporary workspace."""
    return ProjectEngine(paths=isolated_paths)
