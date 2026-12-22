"""Deterministic timeline calculation and scene configuration validation."""

from __future__ import annotations

from dataclasses import dataclass

from studio.schemas import SceneSpec, SceneType, Storyboard, TransitionType, VideoConfig

PREVIEW_RESOLUTION: tuple[int, int] = (360, 640)


class TimelineError(Exception):
    """Raised when a storyboard timeline or video geometry cannot be resolved."""


@dataclass(frozen=True)
class PlannedScene:
    """Frame-accurate timeline slot for a single scene."""

    scene: SceneSpec
    start_frame: int
    end_frame: int
    frame_count: int
    fps: int
    width: int
    height: int
    start_time_seconds: float
    duration_seconds: float
    overlap_out_seconds: float = 0.0

    @property
    def extra_tail_frames(self) -> int:
        """Extra frames rendered at the tail to absorb crossfade/slide overlap."""
        return round(self.overlap_out_seconds * self.fps)


@dataclass(frozen=True)
class TimelinePlan:
    """Complete deterministic frame-accurate plan for rendering a storyboard."""

    project_id: str
    width: int
    height: int
    fps: int
    preview: bool
    total_frames: int
    total_duration_seconds: float
    scenes: tuple[PlannedScene, ...]

    def get_scene(self, scene_id: str) -> PlannedScene:
        """Return the planned scene matching `scene_id` or raise TimelineError."""
        for planned in self.scenes:
            if planned.scene.scene_id == scene_id:
                return planned
        raise TimelineError(f"Scene '{scene_id}' not found in storyboard.")


CROSSFADE_TRANSITIONS: frozenset[TransitionType] = frozenset(
    {
        TransitionType.CROSSFADE,
        TransitionType.SLIDE_LEFT,
        TransitionType.SLIDE_UP,
        TransitionType.ZOOM,
    }
)


def validate_scene_config(scene: SceneSpec) -> None:
    """Validate scene-type-specific visual_spec requirements."""
    if scene.scene_type == SceneType.IMAGE_SCENE:
        has_path = isinstance(scene.visual_spec.get("image_path"), str) and bool(
            scene.visual_spec["image_path"].strip()
        )
        if not scene.asset_refs and not has_path:
            raise TimelineError(
                f"Scene '{scene.scene_id}' (image_scene) requires at least one entry in "
                "asset_refs or visual_spec.image_path."
            )

    if scene.scene_type == SceneType.DIAGRAM_SCENE:
        nodes = scene.visual_spec.get("nodes")
        if nodes is not None and not isinstance(nodes, list):
            raise TimelineError(
                f"Scene '{scene.scene_id}' (diagram_scene) visual_spec.nodes must be a list."
            )
        edges = scene.visual_spec.get("edges")
        if edges is not None and not isinstance(edges, list):
            raise TimelineError(
                f"Scene '{scene.scene_id}' (diagram_scene) visual_spec.edges must be a list."
            )


class TimelineCalculator:
    """Converts a validated Storyboard + VideoConfig into an integer-frame TimelinePlan."""

    @staticmethod
    def resolve_dimensions(
        video_config: VideoConfig,
        *,
        preview: bool = False,
        resolution: tuple[int, int] | None = None,
    ) -> tuple[int, int]:
        """Resolve and validate output pixel dimensions (even 9:16 for yuv420p)."""
        if resolution is not None:
            width, height = resolution
        elif preview:
            width, height = PREVIEW_RESOLUTION
        else:
            width, height = video_config.width, video_config.height

        if width <= 0 or height <= 0:
            raise TimelineError(f"Invalid render dimensions: {width}x{height}")
        if width % 2 != 0 or height % 2 != 0:
            raise TimelineError(
                f"Render dimensions must be even for yuv420p encoding: {width}x{height}"
            )
        if width * 16 != height * 9:
            raise TimelineError(
                f"Render dimensions {width}x{height} violate 9:16 aspect ratio."
            )
        return width, height

    @classmethod
    def build(
        cls,
        storyboard: Storyboard,
        video_config: VideoConfig,
        *,
        preview: bool = False,
        resolution: tuple[int, int] | None = None,
        fps_override: int | None = None,
    ) -> TimelinePlan:
        """Compute exact integer frame boundaries without cumulative floating-point drift."""
        width, height = cls.resolve_dimensions(
            video_config,
            preview=preview,
            resolution=resolution,
        )
        fps = fps_override or storyboard.fps or video_config.fps
        if fps < 12 or fps > 60:
            raise TimelineError(f"Unsupported frame rate: {fps} FPS (expected 12-60).")

        planned_scenes: list[PlannedScene] = []
        cumulative_time = 0.0

        for idx, scene in enumerate(storyboard.scenes):
            validate_scene_config(scene)
            if abs(scene.start_time - cumulative_time) > 1e-3:
                raise TimelineError(
                    f"Timeline discontinuity at scene '{scene.scene_id}': "
                    f"expected {cumulative_time:.3f}s, got {scene.start_time:.3f}s."
                )

            start_frame = round(cumulative_time * fps)
            cumulative_time += scene.duration
            end_frame = round(cumulative_time * fps)
            frame_count = end_frame - start_frame
            if frame_count <= 0:
                raise TimelineError(
                    f"Scene '{scene.scene_id}' produces {frame_count} frames at {fps} FPS."
                )

            overlap_out = 0.0
            if idx < len(storyboard.scenes) - 1:
                next_scene = storyboard.scenes[idx + 1]
                if scene.transition_out.type in CROSSFADE_TRANSITIONS:
                    overlap_out = scene.transition_out.duration
                elif next_scene.transition_in.type in CROSSFADE_TRANSITIONS:
                    overlap_out = next_scene.transition_in.duration

                max_overlap = min(scene.duration, next_scene.duration) * 0.49
                if overlap_out > max_overlap:
                    raise TimelineError(
                        f"Cross-scene transition ({overlap_out:.2f}s) between "
                        f"'{scene.scene_id}' and '{next_scene.scene_id}' exceeds half of the shorter scene."
                    )

            planned_scenes.append(
                PlannedScene(
                    scene=scene,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    frame_count=frame_count,
                    fps=fps,
                    width=width,
                    height=height,
                    start_time_seconds=start_frame / fps,
                    duration_seconds=frame_count / fps,
                    overlap_out_seconds=overlap_out,
                )
            )

        total_frames = planned_scenes[-1].end_frame
        return TimelinePlan(
            project_id=storyboard.project_id,
            width=width,
            height=height,
            fps=fps,
            preview=preview,
            total_frames=total_frames,
            total_duration_seconds=total_frames / fps,
            scenes=tuple(planned_scenes),
        )
