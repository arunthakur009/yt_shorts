"""Tests for project lifecycle transitions, evidence enforcement, and recovery."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from studio.config import (
    ASSET_MANIFEST_FILENAME,
    PROJECT_CONFIG_FILENAME,
    PUBLISHING_METADATA_FILENAME,
    QUALITY_REPORT_FILENAME,
)
from studio.lifecycle import (
    InvalidTransitionError,
    LifecycleRecoveryError,
    MissingStageEvidenceError,
)
from studio.project import ProjectEngine
from studio.publishing.approvals import ApprovalManager, compute_sha256
from studio.schemas import (
    ApprovalStage,
    AssetManifest,
    AssetMetadata,
    AssetType,
    LifecycleStage,
    ProjectConfig,
    PublishResult,
    QualityReport,
    SceneSpec,
    Storyboard,
    YouTubeMetadata,
    YouTubeVisibility,
    utc_now,
)


def _update_config(project_dir: Path, **updates: object) -> ProjectConfig:
    cfg_path = project_dir / PROJECT_CONFIG_FILENAME
    cfg = ProjectConfig.model_validate(yaml.safe_load(cfg_path.read_text(encoding="utf-8")))
    for key, val in updates.items():
        if key == "production":
            for pk, pv in val.items():  # type: ignore[union-attr]
                setattr(cfg.production, pk, pv)
        elif key == "publishing":
            for pk, pv in val.items():  # type: ignore[union-attr]
                setattr(cfg.publishing, pk, pv)
    cfg_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    return cfg


def test_invalid_transitions_and_missing_evidence_rejected(engine: ProjectEngine) -> None:
    rec, _, _ = engine.create_project("The Tunguska event mystery")

    # Cannot jump directly from draft to storyboard
    with pytest.raises(InvalidTransitionError):
        engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)

    # Valid draft -> research succeeds (draft evidence exists)
    manifest = engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)
    assert manifest.lifecycle_status == LifecycleStage.RESEARCH

    # Cannot advance research -> script without research artifacts
    with pytest.raises(MissingStageEvidenceError):
        engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)


def test_full_valid_lifecycle_and_recovery_from_failure(engine: ProjectEngine) -> None:
    rec, _, _ = engine.create_project("Why Oak Island remains unsolved")
    pdir = rec.project_dir

    # draft -> research
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)

    # Simulate failure during research, then resume and continue
    failed_manifest = engine.lifecycle.fail_stage(
        project_id=rec.id,
        error_message="Network timeout during source fetch",
    )
    assert failed_manifest.lifecycle_status == LifecycleStage.FAILED
    assert failed_manifest.failed_stage == LifecycleStage.RESEARCH

    # Cannot transition directly while failed
    with pytest.raises(InvalidTransitionError):
        engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)

    resumed_manifest = engine.lifecycle.resume_project(project_id=rec.id)
    assert resumed_manifest.lifecycle_status == LifecycleStage.RESEARCH
    assert resumed_manifest.failed_stage is None

    # Provide research evidence -> script
    (pdir / "research" / "notes.md").write_text("# Research\n- Fact 1\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)

    # Provide script evidence -> storyboard
    (pdir / "script" / "script.md").write_text("Hook -> Story -> Ending\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)

    # Provide storyboard evidence -> assets
    sb = Storyboard(
        project_id=rec.id,
        total_duration=40.0,
        scenes=[
            SceneSpec(scene_id="s1", order=1, title="Hook", start_time=0.0, duration=10.0),
            SceneSpec(scene_id="s2", order=2, title="Clues", start_time=10.0, duration=20.0),
            SceneSpec(scene_id="s3", order=3, title="Close", start_time=30.0, duration=10.0),
        ],
    )
    (pdir / "storyboard" / "storyboard.json").write_text(sb.model_dump_json(indent=2), encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.ASSETS)

    # Provide assets evidence -> production
    asset_file = pdir / "assets" / "map.svg"
    asset_file.write_text("<svg>Oak Island</svg>", encoding="utf-8")
    am = AssetManifest(
        project_id=rec.id,
        updated_at=utc_now(),
        assets=[
            AssetMetadata(
                asset_id="map-1",
                asset_type=AssetType.IMAGE,
                relative_path="assets/map.svg",
                sha256=compute_sha256(asset_file),
                size_bytes=asset_file.stat().st_size,
                created_at=utc_now(),
            )
        ],
    )
    (pdir / ASSET_MANIFEST_FILENAME).write_text(am.model_dump_json(indent=2), encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.PRODUCTION)

    # Provide production evidence -> audio_generation
    (pdir / "production" / "scene_01.py").write_text("# scene spec\n", encoding="utf-8")
    _update_config(pdir, production={"assets_generated": True})
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.AUDIO_GENERATION)

    # Provide audio_generation evidence -> rendering
    from studio.audio import (
        AUDIO_MANIFEST_FILENAME,
        AUDIO_QA_REPORT_FILENAME,
        FINAL_AUDIO_MIX_FILENAME,
        AudioProjectManifest,
        AudioQualityReport,
    )

    mix_file = pdir / FINAL_AUDIO_MIX_FILENAME
    mix_file.parent.mkdir(parents=True, exist_ok=True)
    mix_file.write_bytes(b"RIFF-synthetic-wav-v1")
    mix_sha = compute_sha256(mix_file)
    (pdir / AUDIO_MANIFEST_FILENAME).write_text(
        AudioProjectManifest(
            project_id=rec.id,
            updated_at=utc_now(),
            audio_mode="narration_and_mix",
            mix_output=FINAL_AUDIO_MIX_FILENAME,
            mix_checksum=mix_sha,
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    (pdir / AUDIO_QA_REPORT_FILENAME).write_text(
        AudioQualityReport(
            project_id=rec.id,
            audio_path=FINAL_AUDIO_MIX_FILENAME,
            audio_checksum=mix_sha,
            checked_at=utc_now(),
            passed=True,
            summary="Audio QA passed",
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    _update_config(pdir, production={"audio_generated": True})
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RENDERING)

    # Provide rendered video -> quality_check
    video_file = pdir / "renders" / "final_short.mp4"
    video_file.write_bytes(b"synthetic-mp4-payload-v1")
    _update_config(pdir, production={"render_completed": True})
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.QUALITY_CHECK)

    # Provide QA pass -> review
    qa_report = QualityReport(
        project_id=rec.id,
        video_path="renders/final_short.mp4",
        video_checksum=compute_sha256(video_file),
        checked_at=utc_now(),
        passed=True,
        summary="All checks passed.",
    )
    (pdir / QUALITY_REPORT_FILENAME).write_text(qa_report.model_dump_json(indent=2), encoding="utf-8")
    _update_config(pdir, production={"qa_passed": True})
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.REVIEW)

    # Provide metadata + dual approvals -> approved
    meta = YouTubeMetadata(
        title="Oak Island Mystery",
        description="Short documentary.",
        visibility=YouTubeVisibility.PRIVATE,
    )
    (pdir / PUBLISHING_METADATA_FILENAME).write_text(meta.model_dump_json(indent=2), encoding="utf-8")
    approvals = ApprovalManager()
    approvals.approve_artifact(
        project_dir=pdir,
        stage=ApprovalStage.FINAL_VIDEO,
        artifact_rel_path="renders/final_short.mp4",
    )
    approvals.approve_artifact(
        project_dir=pdir,
        stage=ApprovalStage.METADATA,
        artifact_rel_path=PUBLISHING_METADATA_FILENAME,
    )
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.APPROVED)

    # Provide publish confirmation -> published
    pub_result = PublishResult(
        project_id=rec.id,
        video_id="yt-123",
        url="https://youtu.be/yt-123",
        visibility=YouTubeVisibility.PRIVATE,
        published_at=utc_now(),
    )
    (pdir / "publishing" / "publish_result.json").write_text(
        pub_result.model_dump_json(indent=2),
        encoding="utf-8",
    )
    _update_config(pdir, publishing={"uploaded": True})
    final_manifest = engine.lifecycle.transition(
        project_id=rec.id,
        target_stage=LifecycleStage.PUBLISHED,
    )
    assert final_manifest.lifecycle_status == LifecycleStage.PUBLISHED
    assert LifecycleStage.APPROVED in final_manifest.completed_stages

    # Cannot fail or resume a published project, and SQLite history preserved
    with pytest.raises(LifecycleRecoveryError):
        engine.lifecycle.fail_stage(project_id=rec.id, error_message="too late")
    with pytest.raises(LifecycleRecoveryError):
        engine.lifecycle.resume_project(project_id=rec.id)

    events = engine.registry.get_lifecycle_history(rec.id)
    event_types = [e.event_type for e in events]
    assert "initialized" in event_types
    assert "failed" in event_types
    assert "resumed" in event_types
    assert event_types[-1] == "transition"
