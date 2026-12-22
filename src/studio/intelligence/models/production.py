"""Production plan and creative generation metadata schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from studio.audio.models import SubtitleMode
from studio.schemas import SceneType, StrictModel, utc_now


class PlannedAssetItem(StrictModel):
    """Visual asset requirement identified by the production planner."""

    asset_key: str = Field(..., min_length=1)
    scene_id: str = Field(..., min_length=1)
    kind: Literal["image", "procedural_graphic", "3d_scene"]
    description: str = Field(..., min_length=1)
    reusable_existing_asset_id: str | None = None
    requires_generation_or_sourcing: bool = False


class PlannedMusicRequirement(StrictModel):
    """Music mood, pacing, and ducking requirements for Stage 3 mixing."""

    required: bool = True
    mood: str = Field(..., min_length=1)
    volume: float = Field(default=0.25, ge=0.0, le=2.0)
    ducking_enabled: bool = True
    notes: str = ""


class PlannedSFXRequirement(StrictModel):
    """Suggested sound-effect cue for a scene transition or beat."""

    sfx_id: str = Field(..., min_length=1)
    scene_id: str = Field(..., min_length=1)
    offset_seconds: float = Field(default=0.0, ge=0.0)
    description: str = Field(..., min_length=1)


class ProductionRisk(StrictModel):
    """Identified technical or editorial risk prior to production."""

    code: str = Field(..., min_length=1)
    severity: Literal["low", "medium", "high"]
    description: str = Field(..., min_length=1)
    mitigation: str = ""


class ProductionPlan(StrictModel):
    """Executable production blueprint stored under creative/production_plan.json."""

    project_id: str = Field(..., min_length=3)
    render_backend: Literal["code_driven", "hyperframes"] = "hyperframes"
    width: int = Field(default=1080, ge=360, le=2160)
    height: int = Field(default=1920, ge=640, le=3840)
    fps: int = Field(default=24, ge=24, le=60)
    aspect_ratio: Literal["9:16"] = "9:16"
    target_duration_seconds: float = Field(..., ge=1.0, le=60.0)
    subtitle_mode: SubtitleMode = "word_highlight"
    required_visual_assets: list[PlannedAssetItem] = Field(default_factory=list)
    reusable_asset_ids: list[str] = Field(default_factory=list)
    scenes_requiring_imagery: list[str] = Field(default_factory=list)
    scenes_using_procedural: list[str] = Field(default_factory=list)
    scene_renderer_map: dict[str, SceneType] = Field(default_factory=dict)
    narration_segment_ids: list[str] = Field(default_factory=list)
    music_requirement: PlannedMusicRequirement
    sfx_requirements: list[PlannedSFXRequirement] = Field(default_factory=list)
    transitions: list[str] = Field(default_factory=list)
    risks: list[ProductionRisk] = Field(default_factory=list)
    reference_ids: list[str] = Field(default_factory=list)
    ready_for_human_review: bool = True
    created_at: datetime = Field(default_factory=utc_now)


class ArtifactProvenanceRecord(StrictModel):
    """Provenance, checksums, and dependency state for a creative artifact."""

    artifact_name: str = Field(..., min_length=1)
    relative_path: str = Field(..., min_length=1)
    version: int = Field(default=1, ge=1)
    sha256: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    input_checksums: dict[str, str] = Field(default_factory=dict)
    generated_at: datetime = Field(default_factory=utc_now)
    stale: bool = False
    stale_reason: str | None = None


class GenerationMetadata(StrictModel):
    """Full reproducibility & provenance ledger stored under creative/generation_metadata.json."""

    schema_version: str = "1.0"
    project_id: str = Field(..., min_length=3)
    original_prompt: str = Field(..., min_length=1)
    llm_provider: str = Field(..., min_length=1)
    llm_model: str = Field(..., min_length=1)
    research_provider: str | None = None
    prompt_template_version: str = "1.0"
    generation_settings: dict[str, Any] = Field(default_factory=dict)
    source_urls: list[str] = Field(default_factory=list)
    retrieval_timestamps: list[datetime] = Field(default_factory=list)
    reference_analysis_hashes: dict[str, str] = Field(default_factory=dict)
    artifacts: dict[str, ArtifactProvenanceRecord] = Field(default_factory=dict)
    updated_at: datetime = Field(default_factory=utc_now)
