"""Quality assurance report schemas."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from studio.schemas.common import StrictModel


class QualityCheckItem(StrictModel):
    """Single quality check assertion result."""

    name: str = Field(..., min_length=1)
    passed: bool
    details: str = ""


class QualityReport(StrictModel):
    """Aggregated quality check report for a rendered video artifact."""

    project_id: str = Field(..., min_length=3)
    video_path: str = Field(..., min_length=1)
    video_checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    checked_at: datetime
    passed: bool
    checks: list[QualityCheckItem] = Field(default_factory=list)
    summary: str = ""
