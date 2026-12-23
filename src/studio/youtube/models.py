"""Strict schemas for YouTube OAuth, upload tracking, verification, and history."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import Field, field_validator

from studio.config import SCHEMA_VERSION
from studio.schemas import StrictModel, YouTubeMetadata, YouTubeVisibility

YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_FORCE_SSL_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
DEFAULT_YOUTUBE_SCOPES: tuple[str, ...] = (
    YOUTUBE_UPLOAD_SCOPE,
    YOUTUBE_FORCE_SSL_SCOPE,
)


class UploadState(str, Enum):
    """Explicit state machine for YouTube upload and publication progress."""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    UNCERTAIN = "uncertain"
    FAILED = "failed"
    VERIFIED = "verified"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"


class VerificationState(str, Enum):
    """Post-upload YouTube API verification status."""

    PENDING = "pending"
    VERIFIED = "verified"
    MISMATCH = "mismatch"
    PROCESSING = "processing"
    FAILED = "failed"


class YouTubeChannelInfo(StrictModel):
    """Target YouTube channel identity associated with connected OAuth credentials."""

    channel_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    custom_url: str | None = None


class OAuthClientConfig(StrictModel):
    """Loaded Google OAuth 2.0 desktop/installed client configuration."""

    client_id: str = Field(..., min_length=1)
    client_secret: str = Field(default="")
    auth_uri: str = Field(default="https://accounts.google.com/o/oauth2/v2/auth")
    token_uri: str = Field(default="https://oauth2.googleapis.com/token")
    revoke_uri: str = Field(default="https://oauth2.googleapis.com/revoke")
    redirect_uris: list[str] = Field(default_factory=lambda: ["http://127.0.0.1"])


class OAuthTokenRecord(StrictModel):
    """Persisted user OAuth token payload stored outside project directories."""

    access_token: str = Field(..., min_length=1)
    refresh_token: str | None = None
    token_type: str = Field(default="Bearer")
    scopes: list[str] = Field(default_factory=lambda: list(DEFAULT_YOUTUBE_SCOPES))
    expires_at: datetime
    client_id: str = Field(..., min_length=1)
    token_uri: str = Field(default="https://oauth2.googleapis.com/token")
    revoke_uri: str = Field(default="https://oauth2.googleapis.com/revoke")
    channel: YouTubeChannelInfo | None = None
    connected_at: datetime

    @field_validator("expires_at", "connected_at")
    @classmethod
    def ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class YouTubeAccountStatus(StrictModel):
    """Safe, secret-free status report for connected YouTube OAuth account."""

    connected: bool
    credentials_dir: str
    credentials_file: str
    client_secrets_configured: bool
    client_secrets_path: str | None = None
    scopes: list[str] = Field(default_factory=list)
    token_expires_at: datetime | None = None
    needs_refresh: bool = False
    channel: YouTubeChannelInfo | None = None
    error: str | None = None


class ThumbnailValidationResult(StrictModel):
    """Validation report for a custom YouTube thumbnail image."""

    valid: bool
    path: str
    mime_type: str | None = None
    width: int | None = None
    height: int | None = None
    size_bytes: int = 0
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class YouTubePublishRecord(StrictModel):
    """Persistent record of one YouTube upload/publish attempt."""

    attempt_id: str = Field(..., min_length=1)
    project_id: str = Field(..., min_length=3)
    render_version: str = Field(..., min_length=1)
    video_path: str = Field(..., min_length=1)
    video_checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    metadata_checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    metadata_snapshot: YouTubeMetadata
    channel_id: str | None = None
    channel_title: str | None = None
    youtube_video_id: str | None = None
    youtube_url: str | None = None
    privacy_status: YouTubeVisibility = YouTubeVisibility.PRIVATE
    upload_state: UploadState = UploadState.NOT_STARTED
    # Write-capable secret: kept in SQLite for resume, never serialized to JSON or repr.
    session_uri: str | None = Field(default=None, exclude=True, repr=False)
    bytes_uploaded: int = Field(default=0, ge=0)
    total_bytes: int = Field(default=0, ge=0)
    verification_state: VerificationState = VerificationState.PENDING
    scheduled_publish_at: datetime | None = None
    approval_ids: list[str] = Field(default_factory=list)
    retry_count: int = Field(default=0, ge=0)
    thumbnail_applied: bool | None = None
    thumbnail_note: str | None = None
    playlist_added: bool | None = None
    playlist_note: str | None = None
    error_message: str | None = None
    started_at: datetime
    completed_at: datetime | None = None
    updated_at: datetime


class YouTubeHistoryLedger(StrictModel):
    """Project-local mirror of publishing attempts under publishing/history.json."""

    schema_version: str = SCHEMA_VERSION
    project_id: str = Field(..., min_length=3)
    updated_at: datetime
    attempts: list[YouTubePublishRecord] = Field(default_factory=list)


class YouTubePrepareSummary(StrictModel):
    """Reviewable pre-upload summary produced by prepare/metadata inspection."""

    project_id: str
    title: str
    lifecycle_status: str
    render_version: str
    video_path: str
    video_checksum: str
    metadata_path: str
    metadata: YouTubeMetadata
    metadata_checksum: str
    qa_passed: bool
    final_video_approved: bool
    metadata_approved: bool
    release_approvals: list[str] = Field(default_factory=list)
    thumbnail_validation: ThumbnailValidationResult | None = None
    target_channel: YouTubeChannelInfo | None = None
    warnings: list[str] = Field(default_factory=list)


class YouTubeVerificationResult(StrictModel):
    """Comparison between intended local upload metadata and remote YouTube video."""

    attempt_id: str
    project_id: str
    youtube_video_id: str
    youtube_url: str
    verified: bool
    upload_state: UploadState
    verification_state: VerificationState
    processing_status: str | None = None
    remote_upload_status: str | None = None
    failure_reason: str | None = None
    actual_channel_id: str | None = None
    actual_title: str | None = None
    actual_description: str | None = None
    actual_privacy_status: YouTubeVisibility | None = None
    actual_publish_at: datetime | None = None
    actual_tags: list[str] = Field(default_factory=list)
    mismatches: list[str] = Field(default_factory=list)
