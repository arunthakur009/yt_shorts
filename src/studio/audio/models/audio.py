"""Pydantic models for TTS synthesis results, audio assets, timeline, mix, and QA."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from studio.audio.base import AUDIO_CHANNELS, AUDIO_SAMPLE_RATE
from studio.audio.models.script import TTSProviderType
from studio.schemas.common import StrictModel
from studio.schemas.quality import QualityCheckItem


class WordTiming(StrictModel):
    """Exact provider-supplied word boundary timing relative to segment or timeline start."""

    word: str = Field(..., min_length=1)
    start_seconds: float = Field(..., ge=0.0)
    end_seconds: float = Field(..., ge=0.0)

    @model_validator(mode="after")
    def _validate_order(self) -> "WordTiming":
        if self.end_seconds < self.start_seconds:
            raise ValueError("WordTiming end_seconds cannot be less than start_seconds.")
        return self


class VoiceInfo(StrictModel):
    """Metadata describing an available TTS voice."""

    voice_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    language: str = Field(..., min_length=2)
    gender: str | None = None
    provider: TTSProviderType
    metadata: dict[str, Any] = Field(default_factory=dict)


class TTSCapabilities(StrictModel):
    """Capability flags exposed by a TTS provider."""

    provider: TTSProviderType
    supports_word_timing: bool
    supports_pitch: bool
    supports_rate: bool
    supports_volume: bool
    is_local: bool
    requires_network: bool
    requires_api_key: bool = False


class SegmentSynthesisResult(StrictModel):
    """Metadata and checksum for a synthesized narration segment audio file."""

    segment_id: str = Field(..., min_length=1)
    audio_path: str = Field(..., min_length=1)
    sample_rate: int = Field(..., ge=8000, le=192000)
    channels: int = Field(default=1, ge=1, le=8)
    duration_seconds: float = Field(..., gt=0.0)
    voice_id: str = Field(..., min_length=1)
    provider: TTSProviderType
    cache_key: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    cached: bool = False
    settings: dict[str, Any] = Field(default_factory=dict)
    word_timings: list[WordTiming] = Field(default_factory=list)
    checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")


class AudioAssetEntry(StrictModel):
    """Project-local music or SFX asset with provenance, licence, and probe metadata."""

    asset_id: str = Field(..., min_length=1)
    kind: Literal["music", "sfx", "narration", "mix"]
    relative_path: str = Field(..., min_length=1)
    filename: str = Field(..., min_length=1)
    source: str = Field(default="local_file", min_length=1)
    licence: str = Field(default="unspecified_local", min_length=1)
    attribution: str = ""
    sha256: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    duration_seconds: float = Field(..., gt=0.0)
    sample_rate: int = Field(..., ge=8000, le=192000)
    channels: int = Field(..., ge=1, le=8)
    added_at: datetime


class AudioAssetLibrary(StrictModel):
    """Registry of project-local audio assets stored in audio/audio_assets.json."""

    schema_version: str = "1.0"
    project_id: str = Field(..., min_length=3)
    updated_at: datetime
    assets: list[AudioAssetEntry] = Field(default_factory=list)

    def get(self, asset_id: str) -> AudioAssetEntry | None:
        return next((a for a in self.assets if a.asset_id == asset_id), None)


class MusicTrackConfig(StrictModel):
    """Background music track placement, looping, fading, and ducking config."""

    asset_id: str = Field(..., min_length=1)
    start_seconds: float = Field(default=0.0, ge=0.0)
    duration_seconds: float | None = Field(default=None, gt=0.0)
    trim_start_seconds: float = Field(default=0.0, ge=0.0)
    loop: bool = False
    volume: float = Field(default=0.25, ge=0.0, le=2.0)
    fade_in_seconds: float = Field(default=0.4, ge=0.0, le=10.0)
    fade_out_seconds: float = Field(default=0.8, ge=0.0, le=10.0)
    ducking_enabled: bool = True
    duck_threshold: float = Field(default=0.02, gt=0.0, le=0.5)
    duck_ratio: float = Field(default=6.0, ge=1.0, le=20.0)


class SFXTrackConfig(StrictModel):
    """Sound effect placement relative to timeline, scene start, or narration segment."""

    sfx_id: str = Field(..., min_length=1)
    asset_id: str = Field(..., min_length=1)
    relative_to: Literal["timeline", "scene_start", "narration_segment"] = "timeline"
    scene_id: str | None = None
    segment_id: str | None = None
    offset_seconds: float = Field(default=0.0, ge=0.0)
    trim_start_seconds: float = Field(default=0.0, ge=0.0)
    duration_seconds: float | None = Field(default=None, gt=0.0)
    volume: float = Field(default=0.85, ge=0.0, le=2.0)
    fade_in_seconds: float = Field(default=0.0, ge=0.0, le=5.0)
    fade_out_seconds: float = Field(default=0.1, ge=0.0, le=5.0)


class VolumeAutomationPoint(StrictModel):
    """Keyframe for track volume automation."""

    time_seconds: float = Field(..., ge=0.0)
    volume: float = Field(..., ge=0.0, le=2.0)


class AudioMixSpec(StrictModel):
    """Declarative FFmpeg audio mix configuration."""

    project_id: str = Field(..., min_length=3)
    target_lufs: float = Field(default=-16.0, ge=-30.0, le=-8.0)
    true_peak_db: float = Field(default=-1.5, ge=-6.0, le=-0.1)
    sample_rate: int = Field(default=AUDIO_SAMPLE_RATE, ge=16000, le=96000)
    channels: int = Field(default=AUDIO_CHANNELS, ge=1, le=2)
    narration_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    narration_automation: list[VolumeAutomationPoint] = Field(default_factory=list)
    music: MusicTrackConfig | None = None
    sfx: list[SFXTrackConfig] = Field(default_factory=list)
    overrun_policy: Literal["fail", "trim_music_only"] = "trim_music_only"


class TimelineNarrationClip(StrictModel):
    """Resolved narration segment positioned on the master audio timeline."""

    segment_id: str
    scene_id: str | None = None
    audio_path: str
    start_seconds: float = Field(..., ge=0.0)
    end_seconds: float = Field(..., gt=0.0)
    duration_seconds: float = Field(..., gt=0.0)
    pause_before_ms: int = 0
    pause_after_ms: int = 0
    word_timings: list[WordTiming] = Field(default_factory=list)


class TimelineTrackClip(StrictModel):
    """Resolved music or SFX clip positioned on the master audio timeline."""

    clip_id: str
    kind: Literal["music", "sfx"]
    asset_id: str
    audio_path: str
    start_seconds: float = Field(..., ge=0.0)
    end_seconds: float = Field(..., gt=0.0)
    duration_seconds: float = Field(..., gt=0.0)
    trim_start_seconds: float = 0.0
    loop: bool = False
    volume: float = 1.0
    fade_in_seconds: float = 0.0
    fade_out_seconds: float = 0.0
    ducking_enabled: bool = False
    duck_threshold: float = 0.02
    duck_ratio: float = 6.0


class AudioTimelinePlan(StrictModel):
    """Complete independent audio timeline derived from measured segment/asset durations."""

    project_id: str
    total_duration_seconds: float = Field(..., gt=0.0)
    narration_end_seconds: float = Field(default=0.0, ge=0.0)
    narration_clips: list[TimelineNarrationClip] = Field(default_factory=list)
    music_clip: TimelineTrackClip | None = None
    sfx_clips: list[TimelineTrackClip] = Field(default_factory=list)


class AudioQualityReport(StrictModel):
    """Technical QA report for generated/mixed audio outputs."""

    project_id: str = Field(..., min_length=3)
    audio_path: str = Field(..., min_length=1)
    audio_checksum: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    checked_at: datetime
    passed: bool
    sample_rate: int | None = None
    channels: int | None = None
    duration_seconds: float | None = None
    integrated_lufs: float | None = None
    max_volume_db: float | None = None
    checks: list[QualityCheckItem] = Field(default_factory=list)
    summary: str = ""
    disclaimer: str = (
        "Technical QA verifies stream format, loudness, peak levels, silence, and duration; "
        "it does not evaluate subjective voice naturalness or artistic quality."
    )


class AudioProjectManifest(StrictModel):
    """Persistent audio production manifest stored in audio/audio_manifest.json."""

    schema_version: str = "1.0"
    project_id: str = Field(..., min_length=3)
    updated_at: datetime
    audio_mode: Literal["narration_and_mix", "music_only", "video_only"] = "narration_and_mix"
    provider: TTSProviderType | None = None
    voice: str | None = None
    script_checksum: str | None = None
    narration_segments: list[SegmentSynthesisResult] = Field(default_factory=list)
    subtitles: dict[str, str] = Field(default_factory=dict)
    mix_output: str | None = None
    mix_checksum: str | None = None
    input_checksums: dict[str, str] = Field(default_factory=dict)
