"""Pydantic schemas for narration scripts, segments, and pronunciation overrides."""

from __future__ import annotations

import re
from enum import Enum

from pydantic import Field, field_validator, model_validator

from studio.schemas.common import StrictModel
from studio.schemas.storyboard import Storyboard

SEGMENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
LANGUAGE_PATTERN = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$")
PITCH_PATTERN = re.compile(r"^[+-]?\d+(?:\.\d+)?(?:Hz|st|%)$")


class TTSProviderType(str, Enum):
    """Supported TTS synthesis providers."""

    EDGE_TTS = "edge_tts"
    KOKORO = "kokoro"


class PronunciationOverride(StrictModel):
    """Word or phrase replacement applied prior to TTS synthesis."""

    term: str = Field(..., min_length=1, max_length=120)
    replacement: str = Field(..., min_length=1, max_length=200)


class NarrationSegment(StrictModel):
    """Single ordered narration segment inside a script."""

    id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1)
    scene_id: str | None = None
    emotion: str | None = None
    style: str | None = None
    pause_before_ms: int = Field(default=0, ge=0, le=30000)
    pause_after_ms: int = Field(default=0, ge=0, le=30000)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    pitch: str | None = None
    volume: float | None = Field(default=None, ge=0.0, le=2.0)
    pronunciations: list[PronunciationOverride] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not SEGMENT_ID_PATTERN.match(value):
            raise ValueError(
                f"Invalid segment id '{value}'. Must match ^[A-Za-z0-9][A-Za-z0-9_-]{{0,63}}$."
            )
        return value

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Narration segment text cannot be empty or whitespace.")
        return value

    @field_validator("pitch")
    @classmethod
    def _validate_pitch(cls, value: str | None) -> str | None:
        if value is not None and not PITCH_PATTERN.match(value):
            raise ValueError(
                f"Invalid pitch '{value}'. Expected formats like '+0Hz', '-10Hz', '+2st', or '+5%'."
            )
        return value


class NarrationScript(StrictModel):
    """Validated narration script input driving TTS generation and timing."""

    script_id: str = Field(default="main_narration", min_length=1, max_length=64)
    language: str = Field(..., min_length=2, max_length=32)
    provider: TTSProviderType
    voice: str = Field(..., min_length=1, max_length=128)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    pitch: str = Field(default="+0Hz")
    volume: float = Field(default=1.0, ge=0.0, le=2.0)
    pronunciations: list[PronunciationOverride] = Field(default_factory=list)
    segments: list[NarrationSegment] = Field(..., min_length=1)

    @field_validator("language")
    @classmethod
    def _validate_language(cls, value: str) -> str:
        if not LANGUAGE_PATTERN.match(value):
            raise ValueError(
                f"Invalid BCP-47 language tag '{value}' (examples: 'en-US', 'en-GB', 'en-us')."
            )
        return value

    @field_validator("voice")
    @classmethod
    def _validate_voice(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Voice identifier cannot be empty or whitespace.")
        return value.strip()

    @field_validator("pitch")
    @classmethod
    def _validate_pitch(cls, value: str) -> str:
        if not PITCH_PATTERN.match(value):
            raise ValueError(
                f"Invalid pitch '{value}'. Expected formats like '+0Hz', '-10Hz', '+2st', or '+5%'."
            )
        return value

    @model_validator(mode="after")
    def _validate_unique_segment_ids(self) -> "NarrationScript":
        seen: set[str] = set()
        for seg in self.segments:
            if seg.id in seen:
                raise ValueError(f"Duplicate narration segment id '{seg.id}'.")
            seen.add(seg.id)
        return self

    def validate_against_storyboard(self, storyboard: Storyboard) -> None:
        """Verify that any scene_id referenced by a segment exists in `storyboard`."""
        valid_ids = {scene.scene_id for scene in storyboard.scenes}
        missing = [
            seg.scene_id
            for seg in self.segments
            if seg.scene_id is not None and seg.scene_id not in valid_ids
        ]
        if missing:
            raise ValueError(
                f"Narration script references unknown storyboard scene_id(s): {sorted(set(missing))}"
            )
