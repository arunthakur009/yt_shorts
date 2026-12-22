"""Mandatory real MP4 rendering acceptance test for the HyperFrames backend."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageStat
from typer.testing import CliRunner

from studio.cli import app
from studio.config import StudioPaths
from studio.project import ProjectEngine
from studio.publishing.approvals import compute_sha256
from studio.quality import probe_video
from studio.rendering import AssetResolver
from studio.schemas import (
    AssetType,
    BackgroundSpec,
    CameraMotion,
    LifecycleStage,
    SceneSpec,
    SceneType,
    Storyboard,
    TransitionSpec,
    TransitionType,
)

runner = CliRunner()


def _create_source_image(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (720, 1280), (14, 24, 48))
    draw = ImageDraw.Draw(img)
    draw.rectangle([90, 180, 630, 1080], fill=(32, 74, 135), outline=(56, 189, 248), width=10)
    draw.ellipse([180, 420, 540, 780], fill=(245, 158, 11))
    draw.line([(90, 180), (630, 1080)], fill=(248, 250, 252), width=6)
    img.save(path, format="PNG")


def _extract_frame(video_path: Path, timestamp_s: float, out_png: Path) -> None:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{timestamp_s:.3f}",
            "-i",
            str(video_path),
            "-vframes",
            "1",
            str(out_png),
        ],
        shell=False,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"ffmpeg frame extract failed: {proc.stderr}"
    assert out_png.is_file() and out_png.stat().st_size > 0


def test_hyperframes_real_animated_mp4_render_and_frame_inspection(
    isolated_paths: StudioPaths,
    tmp_path: Path,
) -> None:
    """Render a real vertical MP4 via `studio render --renderer hyperframes` and inspect frames."""
    engine = ProjectEngine(paths=isolated_paths)
    rec, _, _ = engine.create_project("HyperFrames real render: Point Nemo")
    pdir = rec.project_dir

    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)
    (pdir / "research" / "notes.md").write_text("# Point Nemo\nRemote ocean pole.\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)
    (pdir / "script" / "script.md").write_text("Deep in the South Pacific.\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)

    src_img = pdir / "assets" / "ocean_map.png"
    _create_source_image(src_img)
    src_sha_before = compute_sha256(src_img)
    AssetResolver.register_asset(
        project_dir=pdir,
        project_id=rec.id,
        asset_id="ocean-map",
        asset_type=AssetType.IMAGE,
        relative_path="assets/ocean_map.png",
    )

    storyboard = Storyboard(
        project_id=rec.id,
        fps=24,
        total_duration=6.0,
        scenes=[
            SceneSpec(
                scene_id="title",
                order=1,
                scene_type=SceneType.TITLE_CARD,
                title="Point Nemo",
                start_time=0.0,
                duration=1.5,
                visual_spec={"eyebrow": "OCEAN POLE", "subtitle": "Furthest Place From Land"},
                transition_in=TransitionSpec(type=TransitionType.FADE, duration=0.25),
            ),
            SceneSpec(
                scene_id="typography",
                order=2,
                scene_type=SceneType.TEXT_SCENE,
                title="Isolation",
                start_time=1.5,
                duration=1.5,
                visual_spec={
                    "body": "Nearest humans are often astronauts overhead",
                    "highlights": ["astronauts", "overhead"],
                },
            ),
            SceneSpec(
                scene_id="photo",
                order=3,
                scene_type=SceneType.IMAGE_SCENE,
                title="Pacific Horizon",
                start_time=3.0,
                duration=1.5,
                caption_text="2,688 km from land",
                asset_refs=["ocean-map"],
                camera_motion=CameraMotion(motion_type="zoom_in", intensity=0.8),
            ),
            SceneSpec(
                scene_id="diagram",
                order=4,
                scene_type=SceneType.DIAGRAM_SCENE,
                title="Distance Breakdown",
                start_time=4.5,
                duration=1.5,
                background=BackgroundSpec(kind="grid"),
                visual_spec={
                    "nodes": [
                        {"id": "n1", "label": "Ducie Island: 2,688 km"},
                        {"id": "n2", "label": "Antarctica: 2,688 km"},
                        {"id": "n3", "label": "ISS Orbit: 400 km"},
                    ]
                },
                transition_out=TransitionSpec(type=TransitionType.FADE, duration=0.25),
            ),
        ],
    )
    sb_path = pdir / "storyboard" / "storyboard.json"
    sb_path.write_text(storyboard.model_dump_json(indent=2), encoding="utf-8")
    sb_sha_before = compute_sha256(sb_path)

    base_arg = str(isolated_paths.base_dir)

    # 1. Preview render via CLI (--renderer hyperframes --preview)
    prev_res = runner.invoke(
        app,
        ["render", rec.id, "--renderer", "hyperframes", "--preview", "--base-dir", base_arg],
    )
    assert prev_res.exit_code == 0, prev_res.output
    preview_mp4 = pdir / "renders" / "preview_v1.mp4"
    assert preview_mp4.is_file() and preview_mp4.stat().st_size > 0

    prev_probe = probe_video(preview_mp4)
    assert (prev_probe.width, prev_probe.height) == (360, 640)
    assert prev_probe.codec_name == "h264"
    assert prev_probe.pix_fmt == "yuv420p"
    assert abs(prev_probe.duration_seconds - 6.0) <= 0.35

    # 2. Extract frames from preview MP4 & verify visible animation + non-blank content
    frames_check_dir = tmp_path / "extracted_frames"
    frames_check_dir.mkdir(parents=True, exist_ok=True)
    timestamps = [0.25, 0.90, 2.00, 2.60, 3.30, 4.10, 4.80, 5.50]
    extracted: list[Path] = []
    for idx, ts in enumerate(timestamps):
        out_png = frames_check_dir / f"f_{idx}.png"
        _extract_frame(preview_mp4, ts, out_png)
        with Image.open(out_png) as img:
            rgb = img.convert("RGB")
            stddev = sum(ImageStat.Stat(rgb).stddev) / 3.0
            assert stddev > 5.0, f"Frame at {ts}s looks visually blank (stddev={stddev:.2f})"
        extracted.append(out_png)

    # Verify animation within scenes (different frames at different timestamps inside same scene)
    for pair in ((0, 1), (2, 3), (4, 5), (6, 7)):
        with Image.open(extracted[pair[0]]) as a, Image.open(extracted[pair[1]]) as b:
            diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
            mean_diff = sum(ImageStat.Stat(diff).mean) / 3.0
            assert mean_diff > 0.2, (
                f"Expected visible animation between frames {pair}, got mean_diff={mean_diff:.3f}"
            )

    # 3. Full final render via CLI (--renderer hyperframes) + QA + lifecycle -> review
    final_res = runner.invoke(
        app,
        ["render", rec.id, "--renderer", "hyperframes", "--base-dir", base_arg],
    )
    assert final_res.exit_code == 0, final_res.output
    final_mp4 = pdir / "renders" / "final_v1.mp4"
    assert final_mp4.is_file() and final_mp4.stat().st_size > 0

    final_probe = probe_video(final_mp4)
    assert (final_probe.width, final_probe.height) == (1080, 1920)
    assert abs(final_probe.fps - 24.0) <= 0.5
    assert final_probe.codec_name == "h264"
    assert final_probe.pix_fmt == "yuv420p"
    assert abs(final_probe.duration_seconds - 6.0) <= 0.35

    # Verify isolated HyperFrames workspace, metadata, untouched source asset & storyboard
    hf_work = pdir / "production" / "hyperframes" / "final_v1"
    assert (hf_work / "index.html").is_file()
    assert (hf_work / "render_manifest.json").is_file()
    hf_meta = json.loads((hf_work / "hyperframes_render_metadata.json").read_text(encoding="utf-8"))
    assert hf_meta["renderer"] == "hyperframes"
    assert hf_meta["hyperframes_version"]
    assert hf_meta["output_checksum"] == compute_sha256(final_mp4)

    assert compute_sha256(src_img) == src_sha_before
    assert compute_sha256(sb_path) == sb_sha_before
    assert engine.status_project(rec.id).current_stage == LifecycleStage.REVIEW
    assert engine.validate_project(rec.id).is_valid

    # 4. Single-scene HyperFrames render works
    scene_res = runner.invoke(
        app,
        [
            "render",
            rec.id,
            "--renderer",
            "hyperframes",
            "--preview",
            "--scene",
            "title",
            "--base-dir",
            base_arg,
        ],
    )
    assert scene_res.exit_code == 0, scene_res.output
    assert (pdir / "renders" / "scene_title_v1.mp4").is_file()

    # 5. Overwrite protection verified on final_v1.mp4
    overwrite_fail = runner.invoke(
        app,
        ["render", rec.id, "--renderer", "hyperframes", "--base-dir", base_arg],
    )
    assert overwrite_fail.exit_code != 0
