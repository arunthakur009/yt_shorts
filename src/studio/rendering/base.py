"""Renderer protocol and request/result contracts for code-driven video rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from studio.schemas import Storyboard, VideoConfig


@dataclass(frozen=True)
class RenderRequest:
    """Inputs required by a renderer backend to produce a Short video."""

    project_id: str
    project_dir: Path
    storyboard: Storyboard
    video_config: VideoConfig
    output_path: Path
    preview: bool = False
    scene_id: str | None = None
    output_version: str | None = None
    overwrite: bool = False
    resume: bool = False
    resolution: tuple[int, int] | None = None
    fps: int | None = None
    work_dir: Path | None = None


@dataclass(frozen=True)
class RenderResult:
    """Outcome produced by a renderer backend."""

    output_path: Path
    duration_seconds: float
    width: int
    height: int
    fps: int
    renderer_name: str
    output_checksum: str = ""
    frame_count: int = 0
    preview: bool = False
    scene_outputs: dict[str, Path] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@runtime_checkable
class Renderer(Protocol):
    """Protocol for code-driven or hybrid rendering backends (Stage 2+)."""

    @property
    def name(self) -> str:
        """Unique identifier for this renderer backend."""
        ...

    def render(self, request: RenderRequest) -> RenderResult:
        """Render a validated storyboard into a final video file."""
        ...
