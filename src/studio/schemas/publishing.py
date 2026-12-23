"""Publishing configuration, metadata, and upload request/result schemas."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import Field, field_validator

from studio.schemas.common import StrictModel


def compute_youtube_tags_length(tags: list[str]) -> int:
    """Calculate total character length of YouTube tags per Data API v3 rules."""
    total = 0
    for idx, tag in enumerate(tags):
        if idx > 0:
            total += 1  # comma separator
        total += (len(tag) + 2) if " " in tag else len(tag)
    return total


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
    thumbnail_path: str | None = None
    playlist_id: str | None = None
    publish_at: datetime | None = None

    @field_validator("title")
    @classmethod
    def validate_title_chars(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("YouTube title cannot be empty or whitespace.")
        if "<" in value or ">" in value:
            raise ValueError("YouTube title cannot contain '<' or '>' characters.")
        return value

    @field_validator("description")
    @classmethod
    def validate_description_bytes_and_chars(cls, value: str) -> str:
        if "<" in value or ">" in value:
            raise ValueError("YouTube description cannot contain '<' or '>' characters.")
        if len(value.encode("utf-8")) > 5000:
            raise ValueError("YouTube description exceeds the 5,000-byte API limit.")
        return value

    @field_validator("tags")
    @classmethod
    def validate_tags_limits(cls, value: list[str]) -> list[str]:
        cleaned = [tag.strip() for tag in value if tag.strip()]
        for tag in cleaned:
            if "<" in tag or ">" in tag:
                raise ValueError(f"YouTube tag cannot contain '<' or '>': {tag!r}")
            if len(tag) > 100:
                raise ValueError(f"Single YouTube tag exceeds 100 characters: {tag!r}")
        if compute_youtube_tags_length(cleaned) > 500:
            raise ValueError(
                "Combined YouTube tags length exceeds the 500-character API limit."
            )
        return cleaned

    @field_validator("publish_at")
    @classmethod
    def validate_publish_at_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("publish_at timestamp must include an explicit timezone (e.g. UTC 'Z' or offset).")
        if value is not None and value.tzinfo is not None:
            return value.astimezone(timezone.utc)
        return value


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
