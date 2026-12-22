"""Project configuration and project manifest schemas."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from studio.config import (
    CONFIG_VERSION,
    DEFAULT_ASPECT_RATIO,
    DEFAULT_FPS,
    DEFAULT_HEIGHT,
    DEFAULT_MAX_DURATION,
    DEFAULT_MIN_DURATION,
    DEFAULT_TARGET_DURATION,
    DEFAULT_WIDTH,
    PROJECT_CONFIG_FILENAME,
    PROJECT_REQUIRED_DIRS,
    SCHEMA_VERSION,
)
from studio.schemas.common import (
    LifecycleStage,
    ProductionStatus,
    ProjectFormat,
    StrictModel,
    VisualBackend,
    VisualStyle,
)
from studio.schemas.publishing import PublishingConfig

PROJECT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")


class ProjectMeta(StrictModel):
    """Core identity and lifecycle state inside project.yaml."""

    id: str = Field(..., min_length=3, max_length=64)
    title: str = Field(..., min_length=1, max_length=160)
    format: ProjectFormat = ProjectFormat.YOUTUBE_SHORT
    status: LifecycleStage = LifecycleStage.DRAFT

    @field_validator("id")
    @classmethod
    def validate_project_id(cls, value: str) -> str:
        if not PROJECT_ID_PATTERN.match(value):
            raise ValueError(
                "Project id must be 3-64 chars of lowercase letters, digits, and single hyphens."
            )
        if "--" in value:
            raise ValueError("Project id must not contain consecutive hyphens.")
        return value


class VideoConfig(StrictModel):
    """Video technical specifications enforcing 9:16 Shorts constraints."""

    width: int = Field(default=DEFAULT_WIDTH, ge=360, le=2160)
    height: int = Field(default=DEFAULT_HEIGHT, ge=640, le=3840)
    fps: int = Field(default=DEFAULT_FPS, ge=24, le=60)
    aspect_ratio: Literal["9:16"] = DEFAULT_ASPECT_RATIO
    target_duration: int = Field(default=DEFAULT_TARGET_DURATION, ge=15, le=60)
    minimum_duration: int = Field(default=DEFAULT_MIN_DURATION, ge=15, le=60)
    maximum_duration: int = Field(default=DEFAULT_MAX_DURATION, ge=15, le=60)

    @model_validator(mode="after")
    def validate_shorts_geometry_and_durations(self) -> "VideoConfig":
        if self.width * 16 != self.height * 9:
            raise ValueError(
                f"Resolution {self.width}x{self.height} does not match 9:16 aspect ratio."
            )
        if self.minimum_duration > self.target_duration:
            raise ValueError("minimum_duration cannot exceed target_duration.")
        if self.target_duration > self.maximum_duration:
            raise ValueError("target_duration cannot exceed maximum_duration.")
        return self


class CreativeConfig(StrictModel):
    """Creative direction and exact prompt preservation."""

    original_prompt: str = Field(..., min_length=1)
    visual_style: VisualStyle = VisualStyle.CINEMATIC
    visual_backend: VisualBackend = VisualBackend.CODE_DRIVEN
    narration: bool = True
    captions: bool = True

    @field_validator("original_prompt")
    @classmethod
    def validate_prompt_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("original_prompt cannot be empty or whitespace.")
        return value


class ProductionState(StrictModel):
    """Stage-by-stage production artifact progress flags."""

    status: ProductionStatus = ProductionStatus.NOT_STARTED
    renderer: str | None = None
    assets_generated: bool = False
    audio_generated: bool = False
    render_completed: bool = False
    qa_passed: bool = False


class ProjectConfig(StrictModel):
    """Complete validated project.yaml schema."""

    project: ProjectMeta
    video: VideoConfig = Field(default_factory=VideoConfig)
    creative: CreativeConfig
    production: ProductionState = Field(default_factory=ProductionState)
    publishing: PublishingConfig = Field(default_factory=PublishingConfig)


class StageHistoryEntry(StrictModel):
    """Immutable audit record of a lifecycle transition or failure event."""

    timestamp: datetime
    from_stage: LifecycleStage | None
    to_stage: LifecycleStage
    event_type: Literal["initialized", "transition", "failed", "resumed"]
    notes: str | None = None
    evidence: list[str] = Field(default_factory=list)
    error_message: str | None = None


class ProjectManifest(StrictModel):
    """Persistent machine-readable manifest stored in project_manifest.json."""

    schema_version: str = SCHEMA_VERSION
    config_version: str = CONFIG_VERSION
    project_id: str
    title: str
    directory_name: str
    format: ProjectFormat = ProjectFormat.YOUTUBE_SHORT
    original_prompt: str
    created_at: datetime
    updated_at: datetime
    lifecycle_status: LifecycleStage = LifecycleStage.DRAFT
    failed_stage: LifecycleStage | None = None
    completed_stages: list[LifecycleStage] = Field(default_factory=list)
    config_file: str = PROJECT_CONFIG_FILENAME
    required_directories: list[str] = Field(
        default_factory=lambda: list(PROJECT_REQUIRED_DIRS)
    )
    artifacts: dict[str, str] = Field(default_factory=dict)
    stage_history: list[StageHistoryEntry] = Field(default_factory=list)
