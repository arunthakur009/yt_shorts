"""Mandatory real MP4 rendering & FFprobe verification tests on CPU."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw
from typer.testing import CliRunner

from studio.cli import app
from studio.config import StudioPaths
from studio.project import ProjectEngine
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


def _make_sample_image(path: Path) -> None:
    """Create a rich high-contrast sample PNG image for image_scene testing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (720, 1280), (18, 32, 64))
    draw = ImageDraw.Draw(img)
    draw.rectangle([80, 220, 640, 1020], fill=(38, 86, 148), outline=(56, 189, 248), width=8)
    draw.ellipse([200, 420, 520, 740], fill=(245, 158, 11))
    img.save(path, format="PNG")


def test_real_mp4_render_with_four_scene_types_and_cli(
    isolated_paths: StudioPaths,
) -> None:
    """Render an actual vertical MP4 using Pillow, Three.js/Chromium, FFmpeg, and verify via FFprobe."""
    engine = ProjectEngine(paths=isolated_paths)
    rec, _, _ = engine.create_project("Real render test: Mary Celeste mystery")
    pdir = rec.project_dir

    # Advance lifecycle properly through research -> script -> storyboard
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)
    (pdir / "research" / "notes.md").write_text("# Mary Celeste\nFound adrift in 1872.\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)
    (pdir / "script" / "script.md").write_text("An abandoned ship sails on.\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)

    # Create and register a real image asset for image_scene
    sample_img = pdir / "assets" / "ship_card.png"
    _make_sample_image(sample_img)
    AssetResolver.register_asset(
        project_dir=pdir,
        project_id=rec.id,
        asset_id="ship-card",
        asset_type=AssetType.IMAGE,
        relative_path="assets/ship_card.png",
    )

    # 4 distinct scene types (title_card, image_scene, diagram_scene, three_scene)
    # Compact duration (4.0s total) & 24 FPS for fast CPU-only test execution.
    storyboard = Storyboard(
        project_id=rec.id,
        fps=24,
        total_duration=4.0,
        scenes=[
            SceneSpec(
                scene_id="intro",
                order=1,
                scene_type=SceneType.TITLE_CARD,
                title="The Ghost Ship",
                start_time=0.0,
                duration=1.0,
                caption_text="December 1872",
                visual_spec={"eyebrow": "ATLANTIC MYSTERY", "subtitle": "Mary Celeste"},
                transition_out=TransitionSpec(type=TransitionType.CROSSFADE, duration=0.25),
            ),
            SceneSpec(
                scene_id="evidence",
                order=2,
                scene_type=SceneType.IMAGE_SCENE,
                title="Intact Vessel",
                start_time=1.0,
                duration=1.0,
                caption_text="Cargo untouched",
                asset_refs=["ship-card"],
                camera_motion=CameraMotion(motion_type="zoom_in", intensity=0.5),
                transition_out=TransitionSpec(type=TransitionType.SLIDE_LEFT, duration=0.25),
            ),
            SceneSpec(
                scene_id="clues",
                order=3,
                scene_type=SceneType.DIAGRAM_SCENE,
                title="Timeline Clues",
                start_time=2.0,
                duration=1.0,
                background=BackgroundSpec(kind="grid"),
                visual_spec={
                    "nodes": [
                        {"id": "n1", "label": "Nov 25: Last Log"},
                        {"id": "n2", "label": "Dec 4: Found Adrift"},
                        {"id": "n3", "label": "Crew Missing"},
                    ]
                },
            ),
            SceneSpec(
                scene_id="finale3d",
                order=4,
                scene_type=SceneType.THREE_SCENE,
                title="Open Mystery",
                start_time=3.0,
                duration=1.0,
                caption_text="Zero answers found",
                camera_motion=CameraMotion(motion_type="orbit", intensity=0.4),
                visual_spec={"variant": "orbital"},
                transition_out=TransitionSpec(type=TransitionType.FADE, duration=0.25),
            ),
        ],
    )
    (pdir / "storyboard" / "storyboard.json").write_text(
        storyboard.model_dump_json(indent=2),
        encoding="utf-8",
    )

    base_arg = str(isolated_paths.base_dir)

    # 1. Render a single scene via CLI
    scene_res = runner.invoke(
        app,
        ["render", rec.id, "--preview", "--scene", "intro", "--base-dir", base_arg],
    )
    assert scene_res.exit_code == 0, scene_res.output
    scene_mp4 = pdir / "renders" / "scene_intro_v1.mp4"
    assert scene_mp4.is_file() and scene_mp4.stat().st_size > 0

    # 2. Render low-res preview via CLI
    prev_res = runner.invoke(
        app,
        ["render", rec.id, "--preview", "--base-dir", base_arg],
    )
    assert prev_res.exit_code == 0, prev_res.output
    preview_mp4 = pdir / "renders" / "preview_v1.mp4"
    assert preview_mp4.is_file() and preview_mp4.stat().st_size > 0
    prev_probe = probe_video(preview_mp4)
    assert (prev_probe.width, prev_probe.height) == (360, 640)
    assert prev_probe.codec_name == "h264"
    assert prev_probe.pix_fmt == "yuv420p"
    assert abs(prev_probe.duration_seconds - 4.0) <= 0.35

    # 3. Render final video via CLI (1080x1920 default) + QA + lifecycle -> review
    final_res = runner.invoke(
        app,
        ["render", rec.id, "--base-dir", base_arg],
    )
    assert final_res.exit_code == 0, final_res.output
    final_mp4 = pdir / "renders" / "final_v1.mp4"
    assert final_mp4.is_file() and final_mp4.stat().st_size > 0

    final_probe = probe_video(final_mp4)
    assert (final_probe.width, final_probe.height) == (1080, 1920)
    assert abs(final_probe.fps - 24.0) <= 0.5
    assert final_probe.codec_name == "h264"
    assert final_probe.pix_fmt == "yuv420p"
    assert abs(final_probe.duration_seconds - 4.0) <= 0.35

    # Lifecycle reached review (not approved/published), and validation passes
    assert engine.status_project(rec.id).current_stage == LifecycleStage.REVIEW
    assert engine.validate_project(rec.id).is_valid

    # 4. Inspect-render CLI works cleanly
    inspect_res = runner.invoke(app, ["inspect-render", rec.id, "--base-dir", base_arg])
    assert inspect_res.exit_code == 0, inspect_res.output
    assert "1080x1920" in inspect_res.stdout
    assert "h264" in inspect_res.stdout
    assert "PASS" in inspect_res.stdout
