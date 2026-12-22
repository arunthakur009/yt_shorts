"""Publishing configuration, metadata, and upload request/result schemas."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import Field

from studio.schemas.common import StrictModel


class PublishingMode(str, Enum):
    """Publishing gate policy modes."""

    APPROVAL_REQUIRED = "approval_required"


class YouTubeVisibility(str, Enum):
    """YouTube video privacy visibility levels."""

    PRIVATE = "private"
    UNLISTED = "unlisted"
    PUBLIC = "public"


class PublishingConfig(StrictModel):
    """Project-level publishing policy and approval state."""

    mode: PublishingMode = PublishingMode.APPROVAL_REQUIRED
    default_visibility: YouTubeVisibility = YouTubeVisibility.PRIVATE
    final_video_approved: bool = False
    metadata_approved: bool = False
    uploaded: bool = False


class YouTubeMetadata(StrictModel):
    """Metadata attached to a YouTube Short publication."""

    title: str = Field(..., min_length=1, max_length=100)
    description: str = Field(..., max_length=5000)
    tags: list[str] = Field(default_factory=list)
    category_id: str = Field(default="27", min_length=1)
    visibility: YouTubeVisibility = YouTubeVisibility.PRIVATE
    made_for_kids: bool = False


class PublishRequest(StrictModel):
    """Structured request passed to a publishing provider after policy checks."""

    project_id: str = Field(..., min_length=1)
    video_path: str = Field(..., min_length=1)
    video_checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    metadata: YouTubeMetadata
    metadata_checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    requested_at: datetime


class PublishResult(StrictModel):
    """Outcome returned by a publishing provider."""

    project_id: str
    video_id: str
    url: str
    visibility: YouTubeVisibility
    published_at: datetime
