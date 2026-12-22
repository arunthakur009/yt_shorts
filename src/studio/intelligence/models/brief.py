"""Stage 4 Creative Brief schema for natural-language prompt interpretation."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from studio.schemas import (
    CreativeBrief,
    StrictModel,
    VisualBackend,
    VisualStyle,
    utc_now,
)


class CreativeBriefSpec(StrictModel):
    """Rich creative brief interpreted from a single natural-language prompt."""

    project_id: str = Field(..., min_length=3)
    project_title: str = Field(..., min_length=1, max_length=160)
    original_prompt: str = Field(..., min_length=1)
    topic: str = Field(..., min_length=1, max_length=240)
    content_format: str = Field(default="youtube_short", min_length=1, max_length=64)
    target_duration_seconds: int = Field(default=30, ge=10, le=60)
    aspect_ratio: Literal["9:16"] = "9:16"
    width: int = Field(default=1080, ge=360, le=2160)
    height: int = Field(default=1920, ge=640, le=3840)
    fps: int = Field(default=24, ge=24, le=60)
    target_audience: str = Field(default="Curious general audience", min_length=1)
    language: str = Field(default="en-US", min_length=2, max_length=32)
    tone: str = Field(default="Mysterious, clear, documentary", min_length=1)
    storytelling_style: str = Field(default="documentary", min_length=1)
    visual_style: VisualStyle = VisualStyle.DOCUMENTARY
    visual_backend: VisualBackend = VisualBackend.CODE_DRIVEN
    renderer_preference: Literal["code_driven", "hyperframes"] = "hyperframes"
    narrative_objective: str = Field(..., min_length=1)
    desired_emotional_effect: str = Field(default="Curiosity and awe", min_length=1)
    visual_direction: str = Field(..., min_length=1)
    narration_preference: str = Field(
        default="Concise voice narration with timed captions", min_length=1
    )
    research_required: bool = True
    research_requirements: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(
        default_factory=lambda: [
            "Vertical 9:16 portrait format",
            "Human approval required before production/publishing",
        ]
    )
    inferred_defaults: list[str] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    reference_ids: list[str] = Field(default_factory=list)
    reference_style_profile_path: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @field_validator("original_prompt", "topic", "project_title")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Field cannot be blank.")
        return value

    def to_core_brief(
        self,
        *,
        hook: str,
        core_narrative: str,
        key_facts: list[str] | None = None,
        visual_motifs: list[str] | None = None,
        call_to_action: str | None = None,
    ) -> CreativeBrief:
        """Convert to Stage 1 `studio.schemas.CreativeBrief` for `brief/creative_brief.json`."""
        return CreativeBrief(
            project_id=self.project_id,
            title=self.project_title,
            original_prompt=self.original_prompt,
            hook=hook,
            core_narrative=core_narrative,
            target_audience=self.target_audience,
            tone=self.tone,
            visual_style=self.visual_style,
            visual_backend=self.visual_backend,
            target_duration_seconds=self.target_duration_seconds,
            key_facts=key_facts or [],
            visual_motifs=visual_motifs or [],
            call_to_action=call_to_action,
            created_at=self.created_at,
        )
