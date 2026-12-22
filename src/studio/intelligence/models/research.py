"""Pydantic models for evidence-backed web research reports and sources."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import Field, field_validator

from studio.schemas import StrictModel, utc_now


class ClaimStatus(str, Enum):
    """Evidentiary classification for extracted factual claims."""

    VERIFIED = "verified"
    PARTIALLY_SUPPORTED = "partially_supported"
    UNVERIFIED = "unverified"
    CONFLICTING = "conflicting"
    SPECULATION = "speculation"


class ResearchSource(StrictModel):
    """Deduplicated external source retrieved during research."""

    source_id: str = Field(..., min_length=1, max_length=32)
    url: str = Field(..., min_length=8)
    title: str = Field(..., min_length=1, max_length=400)
    domain: str = Field(default="", max_length=200)
    published_at: str | None = None
    retrieved_at: datetime = Field(default_factory=utc_now)
    snippet: str = Field(default="", max_length=4000)
    summary: str = Field(default="", max_length=2000)
    query: str = Field(default="", max_length=400)
    provider: str = Field(default="web_search", min_length=1)

    @field_validator("url")
    @classmethod
    def _validate_http_url(cls, value: str) -> str:
        lowered = value.strip().lower()
        if not (lowered.startswith("https://") or lowered.startswith("http://")):
            raise ValueError(f"Research source URL must be http(s): {value}")
        return value.strip()


class FactualClaim(StrictModel):
    """Single factual or speculative claim tied strictly to retrieved sources."""

    claim_id: str = Field(..., min_length=1, max_length=48)
    statement: str = Field(..., min_length=1, max_length=1000)
    status: ClaimStatus
    supporting_source_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    notes: str = ""


class ResearchReport(StrictModel):
    """Verified evidence-backed research report stored under creative/research.json."""

    project_id: str = Field(..., min_length=3)
    research_question: str = Field(..., min_length=1)
    research_performed: bool = True
    search_queries: list[str] = Field(default_factory=list)
    sources: list[ResearchSource] = Field(default_factory=list)
    claims: list[FactualClaim] = Field(default_factory=list)
    conflicting_evidence: list[str] = Field(default_factory=list)
    unresolved_uncertainties: list[str] = Field(default_factory=list)
    summary: str = Field(..., min_length=1)
    retrieved_at: datetime = Field(default_factory=utc_now)
