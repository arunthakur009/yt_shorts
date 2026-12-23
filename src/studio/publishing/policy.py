"""Publishing policy gate enforcing QA and explicit human approvals."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from studio.config import (
    PROJECT_CONFIG_FILENAME,
    PUBLISHING_METADATA_FILENAME,
    QUALITY_REPORT_FILENAME,
)
from studio.publishing.approvals import ApprovalManager, compute_sha256
from studio.publishing.base import YouTubePublishingProvider
from studio.schemas import (
    ApprovalStage,
    ApprovalStatus,
    ProjectConfig,
    PublishRequest,
    PublishResult,
    QualityReport,
    YouTubeMetadata,
    YouTubeVisibility,
    utc_now,
)


class PublishingRejectedError(Exception):
    """Raised when a project fails publishing prerequisites or approval gates."""


class PublishingProviderNotConfiguredError(NotImplementedError):
    """Raised when all policy gates pass but no upload provider is supplied."""


class PublishingPolicy:
    """Enforces human approval, checksum integrity, and QA gates before publishing."""

    def __init__(self, approval_manager: ApprovalManager | None = None) -> None:
        self.approval_manager = approval_manager or ApprovalManager()

    def validate_ready_to_publish(
        self,
        *,
        project_dir: Path,
        video_rel_path: str | None = None,
        metadata_rel_path: str = PUBLISHING_METADATA_FILENAME,
    ) -> PublishRequest:
        """Verify all publishing prerequisites and build a PublishRequest."""
        config_path = project_dir / PROJECT_CONFIG_FILENAME
        if not config_path.is_file():
            raise PublishingRejectedError(f"Missing project config: {config_path}")
        config = ProjectConfig.model_validate(
            yaml.safe_load(config_path.read_text(encoding="utf-8"))
        )

        # Reconcile approvals first so any post-approval edits invalidate stale records.
        ledger, invalidations = self.approval_manager.reconcile_approvals(project_dir)
        config = ProjectConfig.model_validate(
            yaml.safe_load(config_path.read_text(encoding="utf-8"))
        )

        reasons: list[str] = list(invalidations)

        # 1. Verify final video approval & file existence
        video_approval = ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO)
        resolved_video_rel = video_rel_path or (
            video_approval.artifact_path if video_approval else None
        )
        video_checksum = ""
        if not resolved_video_rel:
            reasons.append("No final video artifact path or video approval record found.")
        else:
            video_file = project_dir / resolved_video_rel
            if not video_file.is_file() or video_file.stat().st_size == 0:
                reasons.append(f"Completed video artifact is missing or empty: {video_file}")
            else:
                video_checksum = compute_sha256(video_file)

        if not config.publishing.final_video_approved or (
            video_approval is None or video_approval.status != ApprovalStatus.APPROVED
        ):
            reasons.append("Explicit human approval for final_video is missing or invalidated.")
        elif video_checksum and video_approval.artifact_checksum != video_checksum:
            reasons.append("Approval for final_video was given for a different render.")

        # 2. Verify metadata approval & file existence
        metadata_file = project_dir / metadata_rel_path
        metadata_model: YouTubeMetadata | None = None
        metadata_checksum = ""
        if not metadata_file.is_file():
            reasons.append(f"Publishing metadata file is missing: {metadata_file}")
        else:
            try:
                metadata_model = YouTubeMetadata.model_validate(
                    json.loads(metadata_file.read_text(encoding="utf-8"))
                )
                metadata_checksum = compute_sha256(metadata_file)
            except Exception as exc:
                reasons.append(f"Invalid publishing metadata file: {exc}")

        metadata_approval = ledger.latest_for_stage(ApprovalStage.METADATA)
        if not config.publishing.metadata_approved or (
            metadata_approval is None or metadata_approval.status != ApprovalStatus.APPROVED
        ):
            reasons.append("Explicit human approval for metadata is missing or invalidated.")
        elif metadata_checksum and metadata_approval.artifact_checksum != metadata_checksum:
            reasons.append("Approval for metadata was given for different metadata.")

        # 3. Verify quality checks passed against the current video checksum
        qa_path = project_dir / QUALITY_REPORT_FILENAME
        if not config.production.qa_passed:
            reasons.append("Production flag qa_passed is false.")
        if not qa_path.is_file():
            reasons.append(f"Quality report is missing: {qa_path}")
        else:
            try:
                qa_report = QualityReport.model_validate(
                    json.loads(qa_path.read_text(encoding="utf-8"))
                )
                if not qa_report.passed:
                    reasons.append("Quality check report indicates QA failure.")
                elif video_checksum and qa_report.video_checksum != video_checksum:
                    reasons.append(
                        "Quality check report video_checksum does not match current video artifact."
                    )
            except Exception as exc:
                reasons.append(f"Invalid quality report: {exc}")

        if reasons or metadata_model is None or not resolved_video_rel:
            raise PublishingRejectedError(
                "Publishing rejected:\n- " + "\n- ".join(reasons)
            )

        # Enforce default private visibility and separate release/schedule approvals.
        if metadata_model.visibility == YouTubeVisibility.PUBLIC:
            pub_rec = ledger.latest_for_stage(ApprovalStage.PUBLIC_RELEASE)
            if pub_rec is None or pub_rec.status != ApprovalStatus.APPROVED:
                reasons.append(
                    "Public visibility requires a separate active 'public_release' human approval."
                )
        elif metadata_model.visibility == YouTubeVisibility.UNLISTED:
            unl_rec = ledger.latest_for_stage(ApprovalStage.UNLISTED_RELEASE)
            if unl_rec is None or unl_rec.status != ApprovalStatus.APPROVED:
                reasons.append(
                    "Unlisted visibility requires a separate active 'unlisted_release' human approval."
                )

        if metadata_model.publish_at is not None:
            if metadata_model.visibility != YouTubeVisibility.PRIVATE:
                reasons.append(
                    "Scheduled publication requires initial privacyStatus='private'."
                )
            sched_rec = ledger.latest_for_stage(ApprovalStage.SCHEDULED_PUBLICATION)
            if sched_rec is None or sched_rec.status != ApprovalStatus.APPROVED:
                reasons.append(
                    "Scheduled publication requires a separate active 'scheduled_publication' human approval."
                )

        if reasons:
            raise PublishingRejectedError(
                "Publishing rejected:\n- " + "\n- ".join(reasons)
            )

        return PublishRequest(
            project_id=config.project.id,
            video_path=resolved_video_rel,
            video_checksum=video_checksum,
            metadata=metadata_model,
            metadata_checksum=metadata_checksum,
            requested_at=utc_now(),
        )


class PublishingService:
    """Gatekeeper that refuses unapproved uploads before invoking any provider."""

    def __init__(
        self,
        *,
        policy: PublishingPolicy | None = None,
        provider: YouTubePublishingProvider | None = None,
    ) -> None:
        self.policy = policy or PublishingPolicy()
        self.provider = provider

    def publish_project(
        self,
        *,
        project_dir: Path,
        video_rel_path: str | None = None,
        metadata_rel_path: str = PUBLISHING_METADATA_FILENAME,
    ) -> PublishResult:
        """Validate policy gates and delegate upload only if approved and configured."""
        request = self.policy.validate_ready_to_publish(
            project_dir=project_dir,
            video_rel_path=video_rel_path,
            metadata_rel_path=metadata_rel_path,
        )
        if self.provider is None:
            raise PublishingProviderNotConfiguredError(
                "Publishing gates passed, but no upload provider is configured. Upload the exported video manually."
            )
        return self.provider.publish(request)
