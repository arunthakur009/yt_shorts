"""Creative brief schema for Stage 2+ research and script generation."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from studio.schemas.common import StrictModel, VisualBackend, VisualStyle


class CreativeBrief(StrictModel):
    """Structured creative brief distilled from a user prompt and research."""

    project_id: str = Field(..., min_length=3)
    title: str = Field(..., min_length=1, max_length=160)
    original_prompt: str = Field(..., min_length=1)
    hook: str = Field(..., min_length=1, max_length=300)
    core_narrative: str = Field(..., min_length=1)
    target_audience: str = Field(default="Curious general audience", min_length=1)
    tone: str = Field(default="Suspenseful and clear", min_length=1)
    visual_style: VisualStyle = VisualStyle.CINEMATIC
    visual_backend: VisualBackend = VisualBackend.CODE_DRIVEN
    target_duration_seconds: int = Field(default=45, ge=30, le=60)
    key_facts: list[str] = Field(default_factory=list)
    visual_motifs: list[str] = Field(default_factory=list)
    call_to_action: str | None = None
    created_at: datetime
