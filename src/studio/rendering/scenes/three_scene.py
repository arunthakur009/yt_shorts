"""Three.js + Node.js + Headless Chromium scene renderer."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from studio.rendering.assets import ResolvedAsset
from studio.rendering.scenes.base import SceneRenderError
from studio.rendering.timeline import PlannedScene

NODE_RUNNER_DIR = Path(__file__).resolve().parent.parent / "node"
NODE_RUNNER_SCRIPT = NODE_RUNNER_DIR / "render_three.mjs"


class ThreeSceneRenderer:
    """Executes deterministic procedural Three.js scenes via Node.js and Headless Chromium."""

    def __init__(self, *, node_bin: str | None = None) -> None:
        self.node_bin = node_bin or shutil.which("node")

    def render_frames(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        frames_dir: Path,
    ) -> int:
        if not self.node_bin:
            raise SceneRenderError(
                "Node.js executable not found on PATH; required for 'three_scene'."
            )
        if not NODE_RUNNER_SCRIPT.is_file():
            raise SceneRenderError(
                f"Three.js Node runner script missing: {NODE_RUNNER_SCRIPT}"
            )
        if not (NODE_RUNNER_DIR / "node_modules" / "three").is_dir():
            raise SceneRenderError(
                f"Three.js dependencies missing under {NODE_RUNNER_DIR / 'node_modules'}. "
                "Run 'npm install --prefix src/studio/rendering/node'."
            )

        frames_dir.mkdir(parents=True, exist_ok=True)
        total_frames = planned.frame_count + planned.extra_tail_frames
        config_payload = {
            "scene_id": planned.scene.scene_id,
            "title": planned.scene.title,
            "caption_text": planned.scene.caption_text,
            "width": planned.width,
            "height": planned.height,
            "fps": planned.fps,
            "frame_count": planned.frame_count,
            "total_frames": total_frames,
            "frames_dir": str(frames_dir.resolve()),
            "background": planned.scene.background.model_dump(mode="json"),
            "camera_motion": planned.scene.camera_motion.model_dump(mode="json"),
            "visual_spec": planned.scene.visual_spec,
        }
        spec_path = frames_dir.parent / "three_spec.json"
        spec_path.write_text(json.dumps(config_payload, indent=2), encoding="utf-8")

        proc = subprocess.run(
            [self.node_bin, str(NODE_RUNNER_SCRIPT), str(spec_path)],
            shell=False,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0:
            raise SceneRenderError(
                f"Three.js render failed for scene '{planned.scene.scene_id}' "
                f"(exit={proc.returncode}):\n{proc.stderr or proc.stdout}"
            )

        rendered = sorted(frames_dir.glob("frame_*.png"))
        if len(rendered) != total_frames:
            raise SceneRenderError(
                f"Three.js render expected {total_frames} frames, found {len(rendered)} in {frames_dir}."
            )
        return len(rendered)
