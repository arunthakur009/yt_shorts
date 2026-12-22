"""Storyboard intelligence models convertible directly to Stage 2 Storyboard."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from studio.schemas import (
    BackgroundSpec,
    CameraMotion,
    SceneSpec,
    SceneType,
    Storyboard,
    StrictModel,
    TransitionSpec,
    VisualBackend,
)


class PlannedSceneDetail(StrictModel):
    """Rich scene planning definition compatible with Stage 2 `SceneSpec`."""

    scene_id: str = Field(..., min_length=1)
    order: int = Field(..., ge=1)
    scene_type: SceneType
    title: str = Field(..., min_length=1)
    start_time: float = Field(..., ge=0.0)
    duration: float = Field(..., gt=0.0, le=60.0)
    segment_ids: list[str] = Field(default_factory=list)
    visual_description: str = Field(..., min_length=1)
    environment: str = Field(default="Dark atmospheric backdrop", min_length=1)
    subject: str = Field(default="Primary typographic or geometric focal point", min_length=1)
    camera_position: str = Field(default="Centered 9:16 portrait framing", min_length=1)
    lighting: str = Field(default="High-contrast rim lighting", min_length=1)
    motion_notes: str = Field(default="Smooth deterministic reveal", min_length=1)
    animation_instructions: str = Field(default="Timeline-driven easing", min_length=1)
    on_screen_text: str = ""
    narration_text: str = ""
    background: BackgroundSpec = Field(default_factory=BackgroundSpec)
    camera_motion: CameraMotion = Field(default_factory=CameraMotion)
    transition_in: TransitionSpec = Field(default_factory=TransitionSpec)
    transition_out: TransitionSpec = Field(default_factory=TransitionSpec)
    asset_requirements: list[str] = Field(default_factory=list)
    asset_refs: list[str] = Field(default_factory=list)
    renderer_preference: Literal["code_driven", "hyperframes"] = "hyperframes"
    visual_spec: dict[str, Any] = Field(default_factory=dict)
    supporting_claim_ids: list[str] = Field(default_factory=list)


class CreativeStoryboardPlan(StrictModel):
    """Complete storyboard plan convertible directly to Stage 2 `Storyboard`."""

    project_id: str = Field(..., min_length=3)
    title: str = Field(..., min_length=1)
    fps: int = Field(default=24, ge=24, le=60)
    total_duration: float = Field(..., ge=1.0, le=60.0)
    visual_backend: VisualBackend = VisualBackend.CODE_DRIVEN
    renderer_preference: Literal["code_driven", "hyperframes"] = "hyperframes"
    scenes: list[PlannedSceneDetail] = Field(..., min_length=1)
    reference_ids: list[str] = Field(default_factory=list)
    reference_guidance_applied: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_timeline(self) -> "CreativeStoryboardPlan":
        # Reuse Stage 2 Storyboard validation directly to guarantee 100% compatibility
        self.to_stage2_storyboard()
        return self

    def to_stage2_storyboard(self) -> Storyboard:
        """Convert to Stage 2 `studio.schemas.Storyboard`."""
        return Storyboard(
            project_id=self.project_id,
            fps=self.fps,
            total_duration=self.total_duration,
            scenes=[
                SceneSpec(
                    scene_id=s.scene_id,
                    order=s.order,
                    scene_type=s.scene_type,
                    title=s.title,
                    start_time=s.start_time,
                    duration=s.duration,
                    background=s.background,
                    narration_text=s.narration_text,
                    caption_text=s.on_screen_text,
                    visual_backend=self.visual_backend,
                    renderer_hint=s.renderer_preference,
                    visual_spec=s.visual_spec,
                    camera_motion=s.camera_motion,
                    transition_in=s.transition_in,
                    transition_out=s.transition_out,
                    asset_refs=s.asset_refs,
                )
                for s in self.scenes
            ],
        )
