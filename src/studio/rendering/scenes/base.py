"""Scene renderer protocol and shared scene-level exceptions."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from studio.rendering.assets import ResolvedAsset
from studio.rendering.timeline import PlannedScene


class SceneRenderError(Exception):
    """Raised when a scene fails to render its deterministic frames."""


@runtime_checkable
class SceneRenderer(Protocol):
    """Protocol implemented by every modular scene primitive backend."""

    def render_frames(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        frames_dir: Path,
    ) -> int:
        """Render all frames for `planned` into `frames_dir` and return frame count."""
        ...
