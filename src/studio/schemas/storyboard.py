"""Storyboard and scene specification schemas for code-driven Shorts production."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import Field, model_validator

from studio.config import DEFAULT_ASPECT_RATIO, DEFAULT_FPS
from studio.schemas.common import StrictModel, VisualBackend


class SceneType(str, Enum):
    """Supported reusable code-driven scene primitives."""

    TITLE_CARD = "title_card"
    TEXT_SCENE = "text_scene"
    IMAGE_SCENE = "image_scene"
    PROCEDURAL_SCENE = "procedural_scene"
    DIAGRAM_SCENE = "diagram_scene"
    THREE_SCENE = "three_scene"


class TransitionType(str, Enum):
    """Supported entry and exit transition types."""

    NONE = "none"
    FADE = "fade"
    CROSSFADE = "crossfade"
    SLIDE_LEFT = "slide_left"
    SLIDE_UP = "slide_up"
    ZOOM = "zoom"


class TransitionSpec(StrictModel):
    """Declarative transition timing for a scene boundary."""

    type: TransitionType = TransitionType.NONE
    duration: float = Field(default=0.0, ge=0.0, le=3.0)

    @model_validator(mode="before")
    @classmethod
    def _default_duration_for_active_transition(cls, data: Any) -> Any:
        if isinstance(data, dict):
            raw_type = data.get("type", TransitionType.NONE)
            is_active = raw_type not in (TransitionType.NONE, TransitionType.NONE.value)
            if is_active and "duration" not in data:
                return {**data, "duration": 0.4}
        return data

    @model_validator(mode="after")
    def _validate_transition_duration(self) -> "TransitionSpec":
        if self.type == TransitionType.NONE and self.duration > 0.0:
            raise ValueError("Transition type 'none' cannot have duration > 0.")
        return self


class BackgroundSpec(StrictModel):
    """Scene background appearance configuration."""

    kind: Literal["solid", "gradient", "radial", "grid"] = "gradient"
    primary_color: str = Field(default="#0B1020", pattern=r"^#[0-9A-Fa-f]{6}$")
    secondary_color: str = Field(default="#162447", pattern=r"^#[0-9A-Fa-f]{6}$")
    accent_color: str = Field(default="#38BDF8", pattern=r"^#[0-9A-Fa-f]{6}$")


class CameraMotion(StrictModel):
    """Declarative camera motion parameters for a code-driven scene."""

    motion_type: Literal["static", "pan", "zoom_in", "zoom_out", "orbit", "drift"] = "static"
    easing: Literal["linear", "ease_in", "ease_out", "ease_in_out"] = "ease_in_out"
    intensity: float = Field(default=0.25, ge=0.0, le=1.0)


class AudioCue(StrictModel):
    """Timing and cue metadata for narration, music, or SFX in a scene."""

    cue_type: Literal["narration", "music", "sfx"]
    offset_seconds: float = Field(default=0.0, ge=0.0)
    description: str = Field(..., min_length=1)
    asset_id: str | None = None
    volume: float = Field(default=1.0, ge=0.0, le=2.0)


class SceneSpec(StrictModel):
    """Executable scene definition inside a Short storyboard."""

    scene_id: str = Field(..., min_length=1)
    order: int = Field(..., ge=1)
    scene_type: SceneType = SceneType.PROCEDURAL_SCENE
    title: str = Field(..., min_length=1)
    start_time: float = Field(..., ge=0.0)
    duration: float = Field(..., gt=0.0, le=60.0)
    background: BackgroundSpec = Field(default_factory=BackgroundSpec)
    narration_text: str = ""
    caption_text: str = ""
    visual_backend: VisualBackend = VisualBackend.CODE_DRIVEN
    renderer_hint: str | None = None
    visual_spec: dict[str, Any] = Field(default_factory=dict)
    camera_motion: CameraMotion = Field(default_factory=CameraMotion)
    transition_in: TransitionSpec = Field(default_factory=TransitionSpec)
    transition_out: TransitionSpec = Field(default_factory=TransitionSpec)
    audio_cues: list[AudioCue] = Field(default_factory=list)
    asset_refs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_scene_transitions(self) -> "SceneSpec":
        if self.transition_in.duration + self.transition_out.duration > self.duration + 1e-6:
            raise ValueError(
                f"Scene '{self.scene_id}' combined transition durations "
                f"({self.transition_in.duration + self.transition_out.duration:.2f}s) "
                f"exceed scene duration ({self.duration:.2f}s)."
            )
        return self


class Storyboard(StrictModel):
    """Complete ordered sequence of scenes for a YouTube Short."""

    project_id: str = Field(..., min_length=3)
    version: str = Field(default="1.0", min_length=1)
    aspect_ratio: Literal["9:16"] = DEFAULT_ASPECT_RATIO
    fps: int = Field(default=DEFAULT_FPS, ge=24, le=60)
    total_duration: float = Field(..., ge=1.0, le=60.0)
    scenes: list[SceneSpec] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_scene_sequence(self) -> "Storyboard":
        orders = [scene.order for scene in self.scenes]
        expected_orders = list(range(1, len(self.scenes) + 1))
        if orders != expected_orders:
            raise ValueError(
                f"Scene orders must be sequential starting at 1; got {orders}."
            )
        scene_ids = [scene.scene_id for scene in self.scenes]
        if len(set(scene_ids)) != len(scene_ids):
            raise ValueError("Scene IDs within a storyboard must be unique.")

        expected_start = 0.0
        for scene in self.scenes:
            if abs(scene.start_time - expected_start) > 1e-3:
                raise ValueError(
                    f"Timeline gap or overlap at scene '{scene.scene_id}': "
                    f"expected start_time={expected_start:.3f}s, got {scene.start_time:.3f}s."
                )
            expected_start += scene.duration

        computed_duration = round(expected_start, 3)
        if abs(computed_duration - self.total_duration) > 0.25:
            raise ValueError(
                f"Sum of scene durations ({computed_duration}s) does not match "
                f"total_duration ({self.total_duration}s)."
            )
        return self
