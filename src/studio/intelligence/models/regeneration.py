"""Schemas for Stage 4.2 deterministic regeneration plans and agent authoring contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from studio.schemas import StrictModel, utc_now

ArtifactName = Literal["brief", "research", "script", "storyboard", "production_plan"]
ArtifactFreshness = Literal["fresh", "stale", "missing"]


class ArtifactNodeStatus(StrictModel):
    """Dependency and checksum state for a single creative artifact node."""

    artifact_name: ArtifactName
    relative_path: str = Field(..., min_length=1)
    version: int | None = Field(default=None, ge=1)
    sha256: str | None = None
    status: ArtifactFreshness
    stale_reason: str | None = None
    changed_upstream_dependencies: list[ArtifactName] = Field(default_factory=list)
    recorded_input_checksums: dict[str, str] = Field(default_factory=dict)
    expected_input_checksums: dict[str, str] = Field(default_factory=dict)


class RegenerationStep(StrictModel):
    """Ordered step required to restore creative package coherence."""

    order: int = Field(..., ge=1)
    artifact: ArtifactName
    reason: str = Field(..., min_length=1)
    changed_upstreams: list[ArtifactName] = Field(default_factory=list)
    required_inputs: list[ArtifactName] = Field(default_factory=list)
    expected_output_path: str = Field(..., min_length=1)
    validation_checks: list[str] = Field(default_factory=list)
    deterministically_computable: bool = False


class RegenerationPlan(StrictModel):
    """Deterministic minimal regeneration plan derived from the Stage 4 dependency DAG."""

    project_id: str = Field(..., min_length=3)
    plan_id: str = Field(..., min_length=12)
    generated_at: datetime = Field(default_factory=utc_now)
    current_versions: dict[str, int] = Field(default_factory=dict)
    current_hashes: dict[str, str] = Field(default_factory=dict)
    artifact_states: dict[ArtifactName, ArtifactNodeStatus] = Field(default_factory=dict)
    fresh_artifacts: list[ArtifactName] = Field(default_factory=list)
    stale_artifacts: list[ArtifactName] = Field(default_factory=list)
    missing_artifacts: list[ArtifactName] = Field(default_factory=list)
    stale_reasons: dict[str, str] = Field(default_factory=dict)
    changed_upstream_dependencies: dict[str, list[ArtifactName]] = Field(default_factory=dict)
    regeneration_sequence: list[RegenerationStep] = Field(default_factory=list)
    blocked: bool = False
    blocking_reasons: list[str] = Field(default_factory=list)
    ready_for_human_review: bool = False
    summary: str = Field(..., min_length=1)


class ArtifactAuthoringContract(StrictModel):
    """Scoped, deterministic authoring contract delivered to a coding agent for one artifact."""

    project_id: str = Field(..., min_length=3)
    artifact_name: ArtifactName
    current_version: int | None = Field(default=None, ge=1)
    current_status: ArtifactFreshness
    stale_reason: str | None = None
    expected_file_path: str = Field(..., min_length=1)
    original_prompt: str = Field(..., min_length=1)
    current_artifact: dict[str, Any] | None = None
    dependency_hashes: dict[str, str] = Field(default_factory=dict)
    upstream_artifacts: dict[str, dict[str, Any]] = Field(default_factory=dict)
    constraints: dict[str, Any] = Field(default_factory=dict)
    validation_requirements: list[str] = Field(default_factory=list)
    downstream_dependents_on_change: list[ArtifactName] = Field(default_factory=list)
    output_json_schema: dict[str, Any] = Field(default_factory=dict)


class RegenerationOutcome(StrictModel):
    """Structured result emitted after regeneration validation/commit."""

    project_id: str = Field(..., min_length=3)
    status: Literal["coherent", "partially_regenerated", "regenerated", "check_only"]
    dry_run: bool = False
    committed_artifacts: list[ArtifactName] = Field(default_factory=list)
    preserved_fresh_artifacts: list[ArtifactName] = Field(default_factory=list)
    plan: RegenerationPlan
