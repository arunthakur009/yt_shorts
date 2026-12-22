"""Unit tests for Stage 2 storyboard timeline calculations and asset validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from studio.publishing.approvals import compute_sha256
from studio.rendering import (
    PREVIEW_RESOLUTION,
    AssetResolutionError,
    AssetResolver,
    MissingAssetError,
    TimelineCalculator,
    TimelineError,
)
from studio.schemas import (
    AssetType,
    SceneSpec,
    SceneType,
    Storyboard,
    TransitionSpec,
    TransitionType,
    VideoConfig,
)


def test_timeline_frame_math_without_cumulative_drift() -> None:
    storyboard = Storyboard(
        project_id="timeline-test-01",
        fps=30,
        total_duration=4.5,
        scenes=[
            SceneSpec(
                scene_id="s1",
                order=1,
                scene_type=SceneType.TITLE_CARD,
                title="Intro",
                start_time=0.0,
                duration=1.5,
                transition_out=TransitionSpec(type=TransitionType.CROSSFADE, duration=0.3),
            ),
            SceneSpec(
                scene_id="s2",
                order=2,
                scene_type=SceneType.TEXT_SCENE,
                title="Body",
                start_time=1.5,
                duration=1.5,
            ),
            SceneSpec(
                scene_id="s3",
                order=3,
                scene_type=SceneType.PROCEDURAL_SCENE,
                title="Outro",
                start_time=3.0,
                duration=1.5,
            ),
        ],
    )
    plan = TimelineCalculator.build(storyboard, VideoConfig(), preview=True)
    assert (plan.width, plan.height) == PREVIEW_RESOLUTION
    assert plan.fps == 30
    assert plan.total_frames == 135
    assert plan.total_duration_seconds == 4.5
    assert plan.scenes[0].frame_count == 45
    assert plan.scenes[0].extra_tail_frames == 9
    assert plan.scenes[1].start_frame == 45
    assert plan.scenes[2].end_frame == 135


def test_storyboard_rejects_gaps_overlaps_and_bad_transitions() -> None:
    # Gap between scenes
    with pytest.raises(ValidationError, match="gap or overlap"):
        Storyboard(
            project_id="gap-test-01",
            total_duration=4.0,
            scenes=[
                SceneSpec(scene_id="s1", order=1, title="A", start_time=0.0, duration=2.0),
                SceneSpec(scene_id="s2", order=2, title="B", start_time=2.5, duration=1.5),
            ],
        )

    # Combined transitions exceed scene duration
    with pytest.raises(ValidationError, match="exceed scene duration"):
        SceneSpec(
            scene_id="s1",
            order=1,
            title="Too short",
            start_time=0.0,
            duration=1.0,
            transition_in=TransitionSpec(type=TransitionType.FADE, duration=0.6),
            transition_out=TransitionSpec(type=TransitionType.FADE, duration=0.6),
        )

    # image_scene without asset_refs or image_path rejected by timeline
    sb = Storyboard(
        project_id="bad-image-01",
        total_duration=3.0,
        scenes=[
            SceneSpec(
                scene_id="img1",
                order=1,
                scene_type=SceneType.IMAGE_SCENE,
                title="Missing ref",
                start_time=0.0,
                duration=3.0,
            )
        ],
    )
    with pytest.raises(TimelineError, match="image_scene"):
        TimelineCalculator.build(sb, VideoConfig())


def test_asset_resolver_verifies_existence_checksum_and_containment(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    (project_dir / "assets").mkdir(parents=True)
    img_path = project_dir / "assets" / "photo.png"
    img_path.write_bytes(b"png-placeholder-bytes")

    sb = Storyboard(
        project_id="asset-test-01",
        total_duration=3.0,
        scenes=[
            SceneSpec(
                scene_id="img1",
                order=1,
                scene_type=SceneType.IMAGE_SCENE,
                title="Photo",
                start_time=0.0,
                duration=3.0,
                asset_refs=["hero-img"],
            )
        ],
    )

    # Register asset with valid checksum -> resolves cleanly
    AssetResolver.register_asset(
        project_dir=project_dir,
        project_id="asset-test-01",
        asset_id="hero-img",
        asset_type=AssetType.IMAGE,
        relative_path="assets/photo.png",
    )
    resolved = AssetResolver.resolve_storyboard_assets(project_dir=project_dir, storyboard=sb)
    assert resolved["hero-img"].sha256 == compute_sha256(img_path)

    # Corrupt file on disk -> MissingAssetError
    img_path.write_bytes(b"tampered")
    with pytest.raises(MissingAssetError, match="SHA-256 mismatch"):
        AssetResolver.resolve_storyboard_assets(project_dir=project_dir, storyboard=sb)

    # Path traversal outside project_dir rejected
    sb_escape = Storyboard(
        project_id="asset-test-01",
        total_duration=3.0,
        scenes=[
            SceneSpec(
                scene_id="img1",
                order=1,
                scene_type=SceneType.IMAGE_SCENE,
                title="Escape",
                start_time=0.0,
                duration=3.0,
                visual_spec={"image_path": "../../etc/passwd"},
            )
        ],
    )
    with pytest.raises(AssetResolutionError, match="escapes project directory"):
        AssetResolver.resolve_storyboard_assets(project_dir=project_dir, storyboard=sb_escape)
