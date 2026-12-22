"""Code-driven Renderer implementation integrating timeline, assets, scenes, and FFmpeg."""

from __future__ import annotations

import shutil
from pathlib import Path

from studio.publishing.approvals import compute_sha256
from studio.rendering.assets import AssetResolver, ResolvedAsset
from studio.rendering.base import RenderRequest, RenderResult
from studio.rendering.ffmpeg import FFmpegComposer
from studio.rendering.scenes import (
    DEFAULT_SCENE_RENDERERS,
    SceneRenderer,
    resolve_scene_renderer,
)
from studio.rendering.timeline import PlannedScene, TimelineCalculator
from studio.schemas import SceneType


class RenderError(Exception):
    """Raised when rendering fails or violates output overwrite rules."""


class CodeDrivenRenderer:
    """Deterministic, modular code-driven implementation of the Renderer protocol."""

    def __init__(
        self,
        *,
        scene_renderers: dict[SceneType, SceneRenderer] | None = None,
        composer: FFmpegComposer | None = None,
    ) -> None:
        self.scene_renderers = scene_renderers or DEFAULT_SCENE_RENDERERS
        self.composer = composer or FFmpegComposer()

    @property
    def name(self) -> str:
        return "code_driven"

    def _render_single_scene(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        scene_work_dir: Path,
        resume: bool,
    ) -> Path:
        clip_path = scene_work_dir / "clip.mp4"
        frames_dir = scene_work_dir / "frames"

        if resume and clip_path.is_file() and clip_path.stat().st_size > 0:
            return clip_path

        if frames_dir.exists():
            shutil.rmtree(frames_dir)
        frames_dir.mkdir(parents=True, exist_ok=True)

        renderer = resolve_scene_renderer(planned.scene.scene_type, self.scene_renderers)
        expected_frames = planned.frame_count + planned.extra_tail_frames
        written = renderer.render_frames(
            planned=planned,
            assets=assets,
            frames_dir=frames_dir,
        )
        if written != expected_frames:
            raise RenderError(
                f"Scene '{planned.scene.scene_id}' produced {written} frames, expected {expected_frames}."
            )

        return self.composer.encode_scene_frames(
            frames_dir=frames_dir,
            planned=planned,
            output_clip=clip_path,
        )

    def render(self, request: RenderRequest) -> RenderResult:
        """Render a full storyboard or a single scene to MP4."""
        if request.output_path.exists() and not request.overwrite:
            raise RenderError(
                f"Output file already exists: {request.output_path}. "
                "Use --overwrite or specify a new --output-version."
            )

        timeline = TimelineCalculator.build(
            request.storyboard,
            request.video_config,
            preview=request.preview,
            resolution=request.resolution,
            fps_override=request.fps,
        )
        assets = AssetResolver.resolve_storyboard_assets(
            project_dir=request.project_dir,
            storyboard=request.storyboard,
        )

        mode_tag = "preview" if request.preview else "final"
        version_tag = request.output_version or "v1"
        work_root = request.work_dir or (
            request.project_dir / "production" / "renders" / f"{mode_tag}_{version_tag}"
        )
        work_root.mkdir(parents=True, exist_ok=True)

        scene_outputs: dict[str, Path] = {}
        if request.scene_id is not None:
            planned = timeline.get_scene(request.scene_id)
            scene_dir = work_root / "scenes" / planned.scene.scene_id
            clip = self._render_single_scene(
                planned=planned,
                assets=assets,
                scene_work_dir=scene_dir,
                resume=request.resume,
            )
            scene_outputs[planned.scene.scene_id] = clip
            self.composer.compose_clips(
                planned_scenes=(planned,),
                scene_clips=[clip],
                output_path=request.output_path,
                fps=timeline.fps,
            )
            checksum = compute_sha256(request.output_path)
            return RenderResult(
                output_path=request.output_path,
                duration_seconds=planned.duration_seconds,
                width=timeline.width,
                height=timeline.height,
                fps=timeline.fps,
                renderer_name=self.name,
                output_checksum=checksum,
                frame_count=planned.frame_count,
                preview=request.preview,
                scene_outputs=scene_outputs,
            )

        ordered_clips: list[Path] = []
        for planned in timeline.scenes:
            scene_dir = work_root / "scenes" / planned.scene.scene_id
            clip = self._render_single_scene(
                planned=planned,
                assets=assets,
                scene_work_dir=scene_dir,
                resume=request.resume,
            )
            scene_outputs[planned.scene.scene_id] = clip
            ordered_clips.append(clip)

        self.composer.compose_clips(
            planned_scenes=timeline.scenes,
            scene_clips=ordered_clips,
            output_path=request.output_path,
            fps=timeline.fps,
        )
        checksum = compute_sha256(request.output_path)
        return RenderResult(
            output_path=request.output_path,
            duration_seconds=timeline.total_duration_seconds,
            width=timeline.width,
            height=timeline.height,
            fps=timeline.fps,
            renderer_name=self.name,
            output_checksum=checksum,
            frame_count=timeline.total_frames,
            preview=request.preview,
            scene_outputs=scene_outputs,
        )
