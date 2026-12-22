"""Quality auditor protocol and check inputs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from studio.schemas import ProjectConfig, QualityReport


@dataclass(frozen=True)
class QualityAuditRequest:
    """Inputs required to audit a rendered video artifact."""

    project_id: str
    project_dir: Path
    video_path: Path
    config: ProjectConfig
    expected_width: int | None = None
    expected_height: int | None = None
    expected_fps: int | None = None
    expected_duration_seconds: float | None = None
    duration_tolerance_seconds: float = 0.35
    scene_outputs: dict[str, Path] | None = None
    require_audio: bool = False


@runtime_checkable
class QualityAuditor(Protocol):
    """Protocol for automated video/audio/caption quality auditors (Stage 2+)."""

    def audit(self, request: QualityAuditRequest) -> QualityReport:
        """Run quality checks against a rendered Short and return a QualityReport."""
        ...
