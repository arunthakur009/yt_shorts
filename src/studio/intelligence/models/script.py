"""Scriptwriting plan schemas compatible with Stage 3 NarrationScript."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from studio.audio.models import NarrationScript, NarrationSegment, TTSProviderType
from studio.schemas import StrictModel

NarrativeRole = Literal[
    "hook",
    "setup",
    "discovery",
    "escalation",
    "conclusion",
    "call_to_action",
]


class WordBudget(StrictModel):
    """Voice- and rate-aware spoken word budget for the target runtime."""

    target_duration_seconds: float = Field(..., gt=0.0, le=60.0)
    total_pause_seconds: float = Field(..., ge=0.0)
    available_speech_seconds: float = Field(..., gt=0.0)
    effective_words_per_second: float = Field(..., gt=0.5, le=6.0)
    max_words: int = Field(..., ge=5)
    recommended_words: int = Field(..., ge=5)


class ScriptSegmentPlan(StrictModel):
    """Ordered narrative beat with pacing, timing estimate, and claim provenance."""

    id: str = Field(..., min_length=1, max_length=64)
    role: NarrativeRole = "setup"
    scene_id: str | None = None
    text: str = Field(..., min_length=1)
    estimated_duration_seconds: float = Field(..., gt=0.0, le=60.0)
    pause_before_ms: int = Field(default=0, ge=0, le=10000)
    pause_after_ms: int = Field(default=150, ge=0, le=10000)
    pacing_notes: str = ""
    emotion: str | None = None
    supporting_claim_ids: list[str] = Field(default_factory=list)


class ScriptPlan(StrictModel):
    """Structured script plan convertible directly to Stage 3 NarrationScript."""

    project_id: str = Field(..., min_length=3)
    script_id: str = Field(default="main_narration", min_length=1)
    title: str = Field(..., min_length=1)
    hook: str = Field(..., min_length=1)
    conclusion: str = Field(..., min_length=1)
    call_to_action: str | None = None
    language: str = Field(default="en-US", min_length=2)
    provider: TTSProviderType = TTSProviderType.EDGE_TTS
    voice: str = Field(default="en-US-AndrewNeural", min_length=1)
    speed: float = Field(default=1.05, ge=0.5, le=2.0)
    target_duration_seconds: float = Field(..., ge=10.0, le=60.0)
    estimated_total_duration_seconds: float = Field(..., gt=0.0)
    word_budget: WordBudget
    segments: list[ScriptSegmentPlan] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_segments(self) -> "ScriptPlan":
        ids = [s.id for s in self.segments]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate script segment IDs in ScriptPlan.")
        return self

    def to_narration_script(self) -> NarrationScript:
        """Convert to Stage 3 `NarrationScript` without modification."""
        return NarrationScript(
            script_id=self.script_id,
            language=self.language,
            provider=self.provider,
            voice=self.voice,
            speed=self.speed,
            segments=[
                NarrationSegment(
                    id=seg.id,
                    scene_id=seg.scene_id,
                    text=seg.text,
                    emotion=seg.emotion,
                    pause_before_ms=seg.pause_before_ms,
                    pause_after_ms=seg.pause_after_ms,
                )
                for seg in self.segments
            ],
        )
