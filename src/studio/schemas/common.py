"""Shared schema base types, enums, and time utilities."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, ConfigDict


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class StrictModel(BaseModel):
    """Base Pydantic model rejecting unknown keys and validating assignments."""

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=False,
    )


class ProjectFormat(str, Enum):
    """Supported output video formats."""

    YOUTUBE_SHORT = "youtube_short"


class LifecycleStage(str, Enum):
    """Authoritative project lifecycle stages plus failure state."""

    DRAFT = "draft"
    RESEARCH = "research"
    SCRIPT = "script"
    STORYBOARD = "storyboard"
    ASSETS = "assets"
    PRODUCTION = "production"
    AUDIO_GENERATION = "audio_generation"
    RENDERING = "rendering"
    QUALITY_CHECK = "quality_check"
    REVIEW = "review"
    APPROVED = "approved"
    PUBLISHED = "published"
    FAILED = "failed"


PIPELINE_STAGES: tuple[LifecycleStage, ...] = (
    LifecycleStage.DRAFT,
    LifecycleStage.RESEARCH,
    LifecycleStage.SCRIPT,
    LifecycleStage.STORYBOARD,
    LifecycleStage.ASSETS,
    LifecycleStage.PRODUCTION,
    LifecycleStage.AUDIO_GENERATION,
    LifecycleStage.RENDERING,
    LifecycleStage.QUALITY_CHECK,
    LifecycleStage.REVIEW,
    LifecycleStage.APPROVED,
    LifecycleStage.PUBLISHED,
)


class VisualStyle(str, Enum):
    """Supported Shorts visual styles."""

    CINEMATIC = "cinematic"
    DOCUMENTARY = "documentary"
    EDUCATIONAL = "educational"


class VisualBackend(str, Enum):
    """Supported visual generation backends."""

    CODE_DRIVEN = "code_driven"
    HYBRID = "hybrid"
    ASSET_BASED = "asset_based"


class ProductionStatus(str, Enum):
    """High-level production execution state."""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
