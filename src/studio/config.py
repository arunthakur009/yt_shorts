"""Configuration defaults and runtime path resolution for Beyond the Unknown Studio."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PRODUCT_NAME = "Beyond the Unknown Studio"
CONFIG_VERSION = "1.0"
SCHEMA_VERSION = "1.0"

DEFAULT_FORMAT = "youtube_short"
DEFAULT_ASPECT_RATIO = "9:16"
DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
DEFAULT_FPS = 30
DEFAULT_MIN_DURATION = 30
DEFAULT_TARGET_DURATION = 45
DEFAULT_MAX_DURATION = 60
DEFAULT_VISUAL_STYLE = "cinematic"
DEFAULT_VISUAL_BACKEND = "code_driven"
DEFAULT_PUBLISHING_MODE = "approval_required"
DEFAULT_VISIBILITY = "private"

PROJECT_REQUIRED_DIRS: tuple[str, ...] = (
    "brief",
    "research",
    "script",
    "storyboard",
    "assets",
    "production",
    "audio",
    "renders",
    "quality",
    "approvals",
    "publishing",
    "logs",
)

PROJECT_CONFIG_FILENAME = "project.yaml"
PROJECT_MANIFEST_FILENAME = "project_manifest.json"
ASSET_MANIFEST_FILENAME = "assets/asset_manifest.json"
APPROVAL_LEDGER_FILENAME = "approvals/approvals.json"
ORIGINAL_PROMPT_FILENAME = "brief/original_prompt.txt"
PUBLISHING_METADATA_FILENAME = "publishing/metadata.json"
PUBLISHING_HISTORY_FILENAME = "publishing/history.json"
QUALITY_REPORT_FILENAME = "quality/qa_report.json"


def resolve_youtube_credentials_dir() -> Path:
    """Resolve user-local directory for YouTube OAuth client secrets & tokens outside projects."""
    env_dir = os.environ.get("STUDIO_YOUTUBE_CREDENTIALS_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return (base / "beyond-the-unknown-studio" / "youtube").resolve()


def discover_base_dir(start: Path | None = None) -> Path:
    """Locate the studio workspace root or fall back to the starting directory."""
    env_base = os.environ.get("STUDIO_BASE_DIR")
    if env_base:
        return Path(env_base).expanduser().resolve()

    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / "pyproject.toml").is_file() and (candidate / "src" / "studio").is_dir():
            return candidate
    return current


@dataclass(frozen=True)
class StudioPaths:
    """Resolved filesystem paths used by the studio runtime."""

    base_dir: Path
    projects_dir: Path
    state_dir: Path
    db_path: Path
    templates_dir: Path
    references_dir: Path

    @classmethod
    def resolve(
        cls,
        *,
        base_dir: Path | None = None,
        projects_dir: Path | None = None,
        state_dir: Path | None = None,
        db_path: Path | None = None,
        templates_dir: Path | None = None,
        references_dir: Path | None = None,
    ) -> "StudioPaths":
        """Resolve paths from explicit arguments, environment variables, or defaults."""
        resolved_base = (
            base_dir.expanduser().resolve()
            if base_dir is not None
            else discover_base_dir()
        )
        env_projects = os.environ.get("STUDIO_PROJECTS_DIR")
        env_state = os.environ.get("STUDIO_STATE_DIR")
        env_db = os.environ.get("STUDIO_DB_PATH")
        env_templates = os.environ.get("STUDIO_TEMPLATES_DIR")
        env_references = os.environ.get("STUDIO_REFERENCES_DIR")

        resolved_projects = (
            projects_dir.expanduser().resolve()
            if projects_dir is not None
            else (
                Path(env_projects).expanduser().resolve()
                if env_projects
                else resolved_base / "projects"
            )
        )
        resolved_state = (
            state_dir.expanduser().resolve()
            if state_dir is not None
            else (
                Path(env_state).expanduser().resolve()
                if env_state
                else resolved_base / "state"
            )
        )
        resolved_db = (
            db_path.expanduser().resolve()
            if db_path is not None
            else (
                Path(env_db).expanduser().resolve()
                if env_db
                else resolved_state / "studio.db"
            )
        )
        resolved_templates = (
            templates_dir.expanduser().resolve()
            if templates_dir is not None
            else (
                Path(env_templates).expanduser().resolve()
                if env_templates
                else resolved_base / "templates"
            )
        )
        resolved_references = (
            references_dir.expanduser().resolve()
            if references_dir is not None
            else (
                Path(env_references).expanduser().resolve()
                if env_references
                else resolved_base / "references"
            )
        )
        return cls(
            base_dir=resolved_base,
            projects_dir=resolved_projects,
            state_dir=resolved_state,
            db_path=resolved_db,
            templates_dir=resolved_templates,
            references_dir=resolved_references,
        )

    def ensure_runtime_dirs(self) -> None:
        """Create top-level projects and state directories if missing."""
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
