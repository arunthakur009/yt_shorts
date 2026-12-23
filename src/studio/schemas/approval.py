"""Approval record and ledger schemas for human-in-the-loop publishing gates."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import Field

from studio.config import SCHEMA_VERSION
from studio.schemas.common import StrictModel


class ApprovalStage(str, Enum):
    """Artifacts and release actions requiring explicit human approval."""

    FINAL_VIDEO = "final_video"
    METADATA = "metadata"
    PUBLIC_RELEASE = "public_release"
    UNLISTED_RELEASE = "unlisted_release"
    SCHEDULED_PUBLICATION = "scheduled_publication"


class ApprovalStatus(str, Enum):
    """Current validity status of an approval record."""

    APPROVED = "approved"
    INVALIDATED = "invalidated"
    REVOKED = "revoked"


class ApprovalRecord(StrictModel):
    """Checksum-bound human approval record for a project artifact or release action."""

    approval_id: str = Field(..., min_length=1)
    project_id: str = Field(..., min_length=3)
    stage: ApprovalStage
    artifact_path: str = Field(..., min_length=1)
    artifact_checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    approved_artifact_version: int = Field(..., ge=1)
    approved_at: datetime
    approved_by: str = Field(default="human_reviewer", min_length=1)
    status: ApprovalStatus = ApprovalStatus.APPROVED
    notes: str | None = None
    target_channel_id: str | None = None
    target_video_id: str | None = None
    target_visibility: str | None = None
    scheduled_publish_at: datetime | None = None
    invalidated_at: datetime | None = None
    invalidation_reason: str | None = None


class ApprovalLedger(StrictModel):
    """Persistent collection of approval records for a project."""

    schema_version: str = SCHEMA_VERSION
    project_id: str = Field(..., min_length=3)
    updated_at: datetime
    records: list[ApprovalRecord] = Field(default_factory=list)

    def latest_for_stage(self, stage: ApprovalStage) -> ApprovalRecord | None:
        """Return the most recent approval record for a given stage."""
        matching = [record for record in self.records if record.stage == stage]
        return matching[-1] if matching else None
