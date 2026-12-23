"""Tests for checksum-aware approvals, invalidation, and publishing policy gates."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from studio.config import PROJECT_CONFIG_FILENAME, PUBLISHING_METADATA_FILENAME, QUALITY_REPORT_FILENAME
from studio.project import ProjectEngine
from studio.publishing import (
    ApprovalManager,
    PublishingPolicy,
    PublishingProviderNotConfiguredError,
    PublishingRejectedError,
    PublishingService,
    compute_sha256,
)
from studio.schemas import (
    ApprovalStage,
    ApprovalStatus,
    ProjectConfig,
    QualityReport,
    YouTubeMetadata,
    YouTubeVisibility,
    utc_now,
)


def _prepare_rendered_and_qa_project(
    engine: ProjectEngine,
    *,
    qa_passed: bool = True,
) -> tuple[str, Path, Path, Path]:
    rec, _, _ = engine.create_project("The Wow! Signal mystery")
    pdir = rec.project_dir
    video_path = pdir / "renders" / "final_short.mp4"
    video_path.write_bytes(b"video-bytes-v1")

    meta_path = pdir / PUBLISHING_METADATA_FILENAME
    meta = YouTubeMetadata(
        title="The Wow! Signal",
        description="A 72-second radio anomaly from 1977.",
        tags=["space", "mystery", "shorts"],
        visibility=YouTubeVisibility.PRIVATE,
    )
    meta_path.write_text(meta.model_dump_json(indent=2), encoding="utf-8")

    qa = QualityReport(
        project_id=rec.id,
        video_path="renders/final_short.mp4",
        video_checksum=compute_sha256(video_path),
        checked_at=utc_now(),
        passed=qa_passed,
        summary="Passed" if qa_passed else "Audio clipping detected",
    )
    (pdir / QUALITY_REPORT_FILENAME).write_text(qa.model_dump_json(indent=2), encoding="utf-8")

    cfg_path = pdir / PROJECT_CONFIG_FILENAME
    cfg = ProjectConfig.model_validate(yaml.safe_load(cfg_path.read_text(encoding="utf-8")))
    cfg.production.render_completed = True
    cfg.production.qa_passed = qa_passed
    cfg_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False), encoding="utf-8")

    return rec.id, pdir, video_path, meta_path


def test_approval_creation_and_invalidation_on_artifact_change(engine: ProjectEngine) -> None:
    project_id, pdir, video_path, _ = _prepare_rendered_and_qa_project(engine, qa_passed=True)
    manager = ApprovalManager()

    record = manager.approve_artifact(
        project_dir=pdir,
        stage=ApprovalStage.FINAL_VIDEO,
        artifact_rel_path="renders/final_short.mp4",
        approved_by="arun",
    )
    assert record.project_id == project_id
    assert record.artifact_checksum == compute_sha256(video_path)
    assert record.approved_artifact_version == 1
    assert record.status == ApprovalStatus.APPROVED

    # Modify rendered video after approval -> approval must be invalidated
    video_path.write_bytes(b"video-bytes-v2-modified")
    ledger, invalidations = manager.reconcile_approvals(pdir)
    assert len(invalidations) == 1
    latest = ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO)
    assert latest is not None
    assert latest.status == ApprovalStatus.INVALIDATED
    assert latest.invalidated_at is not None

    cfg = ProjectConfig.model_validate(
        yaml.safe_load((pdir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
    )
    assert cfg.publishing.final_video_approved is False


def test_publishing_rejected_without_approvals_or_after_qa_failure(
    engine: ProjectEngine,
) -> None:
    # 1. Rejected without approvals even when QA passed
    _, pdir, video_path, _ = _prepare_rendered_and_qa_project(engine, qa_passed=True)
    service = PublishingService(policy=PublishingPolicy())

    with pytest.raises(PublishingRejectedError, match="final_video"):
        service.publish_project(project_dir=pdir)

    # Approve video only -> still rejected because metadata approval missing
    manager = ApprovalManager()
    manager.approve_artifact(
        project_dir=pdir,
        stage=ApprovalStage.FINAL_VIDEO,
        artifact_rel_path="renders/final_short.mp4",
    )
    with pytest.raises(PublishingRejectedError, match="metadata"):
        service.publish_project(project_dir=pdir)

    # Approve metadata too -> policy passes and the service hits ProviderNotConfiguredError
    manager.approve_artifact(
        project_dir=pdir,
        stage=ApprovalStage.METADATA,
        artifact_rel_path=PUBLISHING_METADATA_FILENAME,
    )
    with pytest.raises(PublishingProviderNotConfiguredError):
        service.publish_project(project_dir=pdir)

    # Modify metadata after approval -> rejected again!
    (pdir / PUBLISHING_METADATA_FILENAME).write_text(
        YouTubeMetadata(
            title="Changed Title",
            description="Changed post-approval.",
            visibility=YouTubeVisibility.PUBLIC,
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    with pytest.raises(PublishingRejectedError, match="metadata"):
        service.publish_project(project_dir=pdir)

    # 2. Rejected when QA failed even if approvals are recorded
    _, pdir_qa_fail, _, _ = _prepare_rendered_and_qa_project(engine, qa_passed=False)
    manager.approve_artifact(
        project_dir=pdir_qa_fail,
        stage=ApprovalStage.FINAL_VIDEO,
        artifact_rel_path="renders/final_short.mp4",
    )
    manager.approve_artifact(
        project_dir=pdir_qa_fail,
        stage=ApprovalStage.METADATA,
        artifact_rel_path=PUBLISHING_METADATA_FILENAME,
    )
    with pytest.raises(PublishingRejectedError, match="qa_passed|Quality"):
        service.publish_project(project_dir=pdir_qa_fail)
