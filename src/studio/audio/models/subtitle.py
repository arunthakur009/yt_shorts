"""Pydantic models for timed subtitle cues, formatting styles, and documents."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from studio.audio.models.audio import WordTiming
from studio.schemas.common import StrictModel

SubtitleMode = Literal["sentence", "phrase", "word_highlight"]


class SubtitleStyle(StrictModel):
    """Caption layout, line wrapping, and HyperFrames styling metadata."""

    font_family: str = "Inter"
    font_size_px: int = Field(default=52, ge=16, le=120)
    text_color: str = Field(default="#F8FAFC", pattern=r"^#[0-9A-Fa-f]{6}$")
    highlight_color: str = Field(default="#38BDF8", pattern=r"^#[0-9A-Fa-f]{6}$")
    background_rgba: str = "rgba(10, 14, 24, 0.82)"
    position: Literal["bottom", "center", "top"] = "bottom"
    max_chars_per_line: int = Field(default=32, ge=10, le=80)
    max_lines: int = Field(default=2, ge=1, le=4)
    min_duration_seconds: float = Field(default=0.35, gt=0.0, le=10.0)
    max_duration_seconds: float = Field(default=6.0, ge=0.5, le=30.0)


class SubtitleCue(StrictModel):
    """Single validated subtitle cue with honest timing provenance."""

    index: int = Field(..., ge=1)
    segment_id: str = Field(..., min_length=1)
    start_seconds: float = Field(..., ge=0.0)
    end_seconds: float = Field(..., gt=0.0)
    text: str = Field(..., min_length=1)
    words: list[WordTiming] = Field(default_factory=list)
    timing_source: Literal["provider_word_boundary", "measured_segment_duration"]

    @model_validator(mode="after")
    def _validate_timing(self) -> "SubtitleCue":
        if self.end_seconds <= self.start_seconds:
            raise ValueError(
                f"Subtitle cue {self.index} must have end_seconds > start_seconds "
                f"({self.start_seconds} >= {self.end_seconds})."
            )
        return self


class SubtitleDocument(StrictModel):
    """Complete ordered subtitle track exported to JSON, SRT, and WebVTT."""

    project_id: str = Field(..., min_length=3)
    script_id: str = Field(..., min_length=1)
    mode: SubtitleMode = "phrase"
    style: SubtitleStyle = Field(default_factory=SubtitleStyle)
    cues: list[SubtitleCue] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_sequence(self) -> "SubtitleDocument":
        prev_end = 0.0
        for expected_idx, cue in enumerate(self.cues, start=1):
            if cue.index != expected_idx:
                raise ValueError(
                    f"Subtitle cue indices must be sequential starting at 1; got {cue.index}."
                )
            if cue.start_seconds < prev_end - 1e-4:
                raise ValueError(
                    f"Overlapping subtitle cue {cue.index}: start={cue.start_seconds:.3f}s < prev_end={prev_end:.3f}s."
                )
            prev_end = cue.end_seconds
        return self
