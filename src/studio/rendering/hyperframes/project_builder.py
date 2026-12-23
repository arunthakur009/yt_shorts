"""Builds isolated, project-local HyperFrames workspaces from Studio storyboards."""

from __future__ import annotations

import html
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from studio.rendering.assets import ResolvedAsset
from studio.rendering.hyperframes.assets import HyperFramesAssetSync
from studio.rendering.hyperframes.scene_adapter import (
    TEMPLATES_DIR,
    HyperFramesSceneAdapter,
    HyperFramesSceneSpec,
)
from studio.rendering.timeline import PlannedScene, TimelinePlan
from studio.schemas import SceneType, Storyboard, utc_now


@dataclass(frozen=True)
class HyperFramesWorkspace:
    """Generated HyperFrames composition workspace inside production/hyperframes/."""

    workspace_dir: Path
    index_html: Path
    compositions_dir: Path
    manifest_path: Path
    scene_files: dict[str, Path]
    total_duration_seconds: float
    width: int
    height: int
    fps: int


class HyperFramesProjectBuilder:
    """Generates HTML/CSS/JS HyperFrames project workspaces without altering source assets."""

    def __init__(self, scene_adapter: HyperFramesSceneAdapter | None = None) -> None:
        self.scene_adapter = scene_adapter or HyperFramesSceneAdapter()

    def build(
        self,
        *,
        workspace_dir: Path,
        storyboard: Storyboard,
        timeline: TimelinePlan,
        resolved_assets: dict[str, ResolvedAsset],
        scene_id: str | None = None,
        hyperframes_version: str = "unknown",
    ) -> HyperFramesWorkspace:
        """Create a complete self-contained HyperFrames composition project."""
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir)
        compositions_dir = workspace_dir / "compositions"
        compositions_dir.mkdir(parents=True, exist_ok=True)

        selected_scenes: tuple[PlannedScene, ...]
        if scene_id is not None:
            selected_scenes = (timeline.get_scene(scene_id),)
        else:
            selected_scenes = timeline.scenes

        include_three = any(
            planned.scene.scene_type == SceneType.THREE_SCENE
            for planned in selected_scenes
        )
        staged = HyperFramesAssetSync.stage(
            workspace_dir=workspace_dir,
            resolved_assets=resolved_assets,
            include_three=include_three,
        )

        adapted: list[HyperFramesSceneSpec] = []
        scene_files: dict[str, Path] = {}
        host_blocks: list[str] = []

        for planned in selected_scenes:
            spec = self.scene_adapter.adapt(
                planned=planned,
                staged_asset_map=staged.asset_map,
                three_rel_path=staged.three_rel_path,
                resolved_assets=resolved_assets,
            )
            adapted.append(spec)
            comp_rel = f"compositions/{spec.dom_id}.html"
            comp_path = workspace_dir / comp_rel
            comp_path.write_text(spec.html_content, encoding="utf-8")
            scene_files[spec.scene_id] = comp_path

            host_start = 0.0 if scene_id is not None else planned.start_time_seconds
            host_blocks.append(
                f'      <div\n'
                f'        id="{html.escape(spec.scene_id)}"\n'
                f'        data-composition-id="{html.escape(spec.scene_id)}"\n'
                f'        data-composition-src="{html.escape(comp_rel)}"\n'
                f'        data-start="{host_start:.4f}"\n'
                f'        data-duration="{spec.duration_seconds:.4f}"\n'
                f'        data-track-index="1"\n'
                f'        data-track-kind="graphics"\n'
                f'        data-width="{spec.width}"\n'
                f'        data-height="{spec.height}"\n'
                f'      ></div>'
            )

        total_duration = (
            selected_scenes[0].duration_seconds
            if scene_id is not None
            else timeline.total_duration_seconds
        )
        root_bg = selected_scenes[0].scene.background.primary_color

        # Write hyperframes.json & meta.json
        hf_cfg_tmpl = (TEMPLATES_DIR / "base" / "hyperframes.json.tmpl").read_text(
            encoding="utf-8"
        )
        (workspace_dir / "hyperframes.json").write_text(hf_cfg_tmpl, encoding="utf-8")
        (workspace_dir / "meta.json").write_text(
            json.dumps(
                {
                    "id": storyboard.project_id,
                    "name": storyboard.project_id,
                    "createdAt": utc_now().isoformat(),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        index_tmpl = (TEMPLATES_DIR / "base" / "index.html.tmpl").read_text(
            encoding="utf-8"
        )
        index_html_text = (
            index_tmpl.replace("__WIDTH__", str(timeline.width))
            .replace("__HEIGHT__", str(timeline.height))
            .replace("__GSAP_SRC__", staged.gsap_rel_path)
            .replace("__ROOT_BG__", root_bg)
            .replace("__TOTAL_DURATION__", f"{total_duration:.4f}")
            .replace("__SCENE_HOSTS__", "\n".join(host_blocks))
        )
        index_path = workspace_dir / "index.html"
        index_path.write_text(index_html_text, encoding="utf-8")

        manifest_path = workspace_dir / "render_manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "renderer": "hyperframes",
                    "hyperframes_version": hyperframes_version,
                    "project_id": storyboard.project_id,
                    "generated_at": utc_now().isoformat(),
                    "width": timeline.width,
                    "height": timeline.height,
                    "fps": timeline.fps,
                    "preview": timeline.preview,
                    "scene_filter": scene_id,
                    "total_duration_seconds": total_duration,
                    "scenes": [
                        {
                            "scene_id": s.scene_id,
                            "dom_id": s.dom_id,
                            "start_seconds": 0.0 if scene_id else s.start_seconds,
                            "duration_seconds": s.duration_seconds,
                            "uses_three": s.uses_three,
                            "composition": f"compositions/{s.dom_id}.html",
                        }
                        for s in adapted
                    ],
                    "staged_assets": {
                        k: {"staged_path": staged.asset_map[k], "sha256": v.sha256}
                        for k, v in resolved_assets.items()
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        return HyperFramesWorkspace(
            workspace_dir=workspace_dir,
            index_html=index_path,
            compositions_dir=compositions_dir,
            manifest_path=manifest_path,
            scene_files=scene_files,
            total_duration_seconds=total_duration,
            width=timeline.width,
            height=timeline.height,
            fps=timeline.fps,
        )
