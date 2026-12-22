"""Pydantic schemas for the Stage 4.3 Reference Library, Analysis Reports, & Style Profiles."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import Field, field_validator

from studio.schemas import StrictModel, utc_now

REFERENCE_MANIFEST_SCHEMA_VERSION = "1.0"
REFERENCE_ANALYSIS_SCHEMA_VERSION = "1.0"
REFERENCE_ANALYZER_VERSION = "1.0"


class ReferenceSourceType(str, Enum):
    """Supported reference source types."""

    LOCAL_FILE = "local_file"
    URL = "url"


class ReferenceAnalysisStatus(str, Enum):
    """Analysis lifecycle status for a registered reference video."""

    PENDING = "pending"
    ANALYZED = "analyzed"
    STALE = "stale"
    FAILED = "failed"
    UNAVAILABLE_URL = "unavailable_url"


class FeasibilityClassification(str, Enum):
    """Mapping from observed reference technique to studio capability readiness."""

    SUPPORTED_DIRECTLY = "supported_directly"
    SUPPORTED_WITH_ADAPTATION = "supported_with_adaptation"
    REQUIRES_FUTURE_CAPABILITY = "requires_future_capability"
    NOT_CURRENTLY_FEASIBLE = "not_currently_feasible"


EvidenceBasis = Literal[
    "measured_metadata",
    "sampled_frames",
    "scene_cut_detection",
    "audio_extraction",
    "transcript",
    "agent_observation",
    "interpretation",
]

CharacteristicCategory = Literal[
    "structure",
    "pacing",
    "visual_language",
    "audio_design",
    "editing_transitions",
    "creative_intent",
]


class SampledFrameMetric(StrictModel):
    """Deterministic frame measurement extracted via FFmpeg and Pillow."""

    timestamp_seconds: float = Field(..., ge=0.0)
    relative_path: str = Field(..., min_length=1)
    mean_luminance: float = Field(..., ge=0.0, le=255.0)
    dominant_hex: str = Field(..., pattern=r"^#[0-9A-Fa-f]{6}$")
    diff_from_prev: float | None = Field(default=None, ge=0.0, le=255.0)


class MeasuredVideoFacts(StrictModel):
    """Strictly measured technical facts from FFprobe, FFmpeg, and Pillow."""

    width: int = Field(..., ge=1)
    height: int = Field(..., ge=1)
    fps: float = Field(..., gt=0.0)
    duration_seconds: float = Field(..., gt=0.0)
    codec_name: str = Field(..., min_length=1)
    pix_fmt: str = Field(..., min_length=1)
    has_audio: bool = False
    audio_codec: str | None = None
    file_size_bytes: int = Field(..., ge=0)
    sha256: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    sampled_frames: list[SampledFrameMetric] = Field(default_factory=list)
    scene_change_timestamps: list[float] = Field(default_factory=list)
    contact_sheet_path: str | None = None
    extracted_audio_path: str | None = None
    transcript_path: str | None = None
    visual_variation_score: float = Field(default=0.0, ge=0.0)


class ExtractedCharacteristic(StrictModel):
    """Single structured observation or interpretation with explicit provenance."""

    characteristic: str = Field(..., min_length=1)
    category: CharacteristicCategory
    description: str = Field(..., min_length=1)
    timing_or_scene: str | None = None
    confidence: float = Field(..., ge=0.0, le=1.0)
    evidence_basis: EvidenceBasis
    kind: Literal["observation", "interpretation"]
    suggested_adaptation: str = ""


class FeasibilityMapping(StrictModel):
    """Maps a reference production technique to existing studio capabilities."""

    technique: str = Field(..., min_length=1)
    studio_capability: str = Field(..., min_length=1)
    classification: FeasibilityClassification
    notes: str = ""


class ReferenceStructureAnalysis(StrictModel):
    """Section A: overall narrative structure of the reference video."""

    total_duration_seconds: float | None = None
    hook_duration_seconds: float | None = None
    introduction_structure: str = "Not inspected at narrative level"
    main_narrative_progression: str = "Not inspected at narrative level"
    reveal_or_payoff: str = "Not inspected at narrative level"
    ending_structure: str = "Not inspected at narrative level"
    cta_present: bool | None = None
    storytelling_format: str = "unknown"
    narrative_density: str = "unknown"


class ReferencePacingAnalysis(StrictModel):
    """Section B: shot pacing, rhythm, and information cadence."""

    average_shot_duration_seconds: float | None = None
    approximate_shot_count: int | None = None
    fast_sections: list[str] = Field(default_factory=list)
    slow_sections: list[str] = Field(default_factory=list)
    rhythm_changes: str = "unknown"
    narration_density: str = "unknown"
    pause_placement: str = "unknown"
    information_density: str = "unknown"
    emotional_pacing: str = "unknown"


class ReferenceVisualAnalysis(StrictModel):
    """Section C: visual language, palette, typography, and motion."""

    dominant_visual_style: str = "unknown"
    color_palette: list[str] = Field(default_factory=list)
    lighting_characteristics: str = "unknown"
    composition: str = "unknown"
    camera_movement: str = "unknown"
    motion_graphics: str = "unknown"
    typography: str = "unknown"
    text_overlay_frequency: str = "unknown"
    uses_diagrams: bool | None = None
    uses_imagery: bool | None = None
    uses_2d_3d_animation: bool | None = None
    visual_transitions: list[str] = Field(default_factory=list)


class ReferenceAudioAnalysis(StrictModel):
    """Section D: audio design, music, SFX, and ducking."""

    audio_present: bool | None = None
    narration_characteristics: str = "unknown"
    music_style: str = "unknown"
    ambient_sound: str = "unknown"
    sfx_characteristics: str = "unknown"
    sound_transition_patterns: str = "unknown"
    music_intensity_changes: str = "unknown"
    audio_ducking_patterns: str = "unknown"
    silence_or_pause_usage: str = "unknown"


class ReferenceEditingAnalysis(StrictModel):
    """Section E: editing, cuts, zooms, and transition patterns."""

    cut_frequency: str = "unknown"
    transition_types: list[str] = Field(default_factory=list)
    visual_continuity: str = "unknown"
    zooms: str = "unknown"
    scene_changes: str = "unknown"
    layering: str = "unknown"
    overlay_usage: str = "unknown"
    motion_driven_transitions: str = "unknown"


class ReferenceCreativeIntent(StrictModel):
    """Section F: retention, suspense, and reveal strategy."""

    hook_strategy: str = "unknown"
    curiosity_building_approach: str = "unknown"
    suspense_progression: str = "unknown"
    information_reveal_pattern: str = "unknown"
    emotional_tone: str = "unknown"
    audience_retention_techniques: list[str] = Field(default_factory=list)
    ending_impact: str = "unknown"


class ReferenceAnalysisReport(StrictModel):
    """Complete structured reference video analysis stored under references/analyses/<id>/."""

    analysis_schema_version: str = REFERENCE_ANALYSIS_SCHEMA_VERSION
    analyzer_version: str = REFERENCE_ANALYZER_VERSION
    reference_id: str = Field(..., min_length=3)
    source_sha256: str | None = None
    source_inspectable: bool = True
    inspection_limitations: list[str] = Field(default_factory=list)
    measured_facts: MeasuredVideoFacts | None = None
    structure: ReferenceStructureAnalysis
    pacing: ReferencePacingAnalysis
    visual_language: ReferenceVisualAnalysis
    audio_design: ReferenceAudioAnalysis
    editing_transitions: ReferenceEditingAnalysis
    creative_intent: ReferenceCreativeIntent
    feasibility_mappings: list[FeasibilityMapping] = Field(default_factory=list)
    characteristics: list[ExtractedCharacteristic] = Field(default_factory=list)
    untrusted_transcript_present: bool = False
    analyzer_mode: Literal["deterministic_local", "agent_reconciled"] = "deterministic_local"
    analyzed_at: datetime = Field(default_factory=utc_now)


class ReferenceEntry(StrictModel):
    """Single registered reference item inside references/manifest.json."""

    reference_id: str = Field(..., min_length=3, max_length=96)
    title: str = Field(..., min_length=1, max_length=200)
    source_type: ReferenceSourceType
    source_url: str | None = None
    original_local_path: str | None = None
    library_video_path: str | None = None
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    has_audio: bool | None = None
    file_size_bytes: int | None = None
    sha256: str | None = None
    date_added: datetime = Field(default_factory=utc_now)
    analysis_status: ReferenceAnalysisStatus = ReferenceAnalysisStatus.PENDING
    analysis_version: str | None = None
    analysis_schema_version: str | None = None
    analysis_json_path: str | None = None
    analysis_markdown_path: str | None = None
    analysis_sha256: str | None = None
    associated_projects: list[str] = Field(default_factory=list)
    user_notes: str = ""
    rights_notes: str = ""

    @field_validator("source_url")
    @classmethod
    def _validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        lowered = value.strip().lower()
        if not (lowered.startswith("https://") or lowered.startswith("http://")):
            raise ValueError(f"Reference URL must start with http:// or https://, got '{value}'.")
        return value.strip()


class ReferenceManifest(StrictModel):
    """Validated registry of all workspace reference videos."""

    schema_version: str = REFERENCE_MANIFEST_SCHEMA_VERSION
    updated_at: datetime = Field(default_factory=utc_now)
    references: list[ReferenceEntry] = Field(default_factory=list)


class ReferenceStyleProfile(StrictModel):
    """Project-level reusable production style synthesized from one or more reference analyses."""

    profile_version: str = "1.0"
    project_id: str = Field(..., min_length=3)
    reference_ids: list[str] = Field(..., min_length=1)
    reference_analysis_hashes: dict[str, str] = Field(default_factory=dict)
    desired_pacing: str = Field(..., min_length=1)
    narrative_structure: str = Field(..., min_length=1)
    visual_direction: str = Field(..., min_length=1)
    color_and_lighting: str = Field(..., min_length=1)
    typography: str = Field(..., min_length=1)
    transition_preferences: list[str] = Field(default_factory=list)
    audio_direction: str = Field(..., min_length=1)
    hook_and_reveal_strategy: str = Field(..., min_length=1)
    editing_rhythm: str = Field(..., min_length=1)
    production_constraints: list[str] = Field(default_factory=list)
    selected_characteristics: list[str] = Field(default_factory=list)
    excluded_characteristics: list[str] = Field(default_factory=list)
    adaptation_guidance: list[str] = Field(default_factory=list)
    direct_observations: list[str] = Field(default_factory=list)
    user_preferences: list[str] = Field(default_factory=list)
    agent_interpretations: list[str] = Field(default_factory=list)
    studio_feasibility_constraints: list[str] = Field(default_factory=list)
    resolved_conflicts: list[str] = Field(default_factory=list)
    affects_script: bool = False
    created_at: datetime = Field(default_factory=utc_now)
