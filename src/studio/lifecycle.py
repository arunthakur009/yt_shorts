"""Stage-based project lifecycle state machine with evidence checks and recovery."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from studio.audio.base import AUDIO_MANIFEST_FILENAME, AUDIO_QA_REPORT_FILENAME
from studio.audio.models import AudioProjectManifest, AudioQualityReport
from studio.config import (
    ASSET_MANIFEST_FILENAME,
    ORIGINAL_PROMPT_FILENAME,
    PROJECT_CONFIG_FILENAME,
    PROJECT_MANIFEST_FILENAME,
    PUBLISHING_METADATA_FILENAME,
    QUALITY_REPORT_FILENAME,
)
from studio.publishing.approvals import ApprovalManager, compute_sha256
from studio.registry import ProjectRegistry
from studio.schemas import (
    PIPELINE_STAGES,
    ApprovalStage,
    ApprovalStatus,
    AssetManifest,
    LifecycleStage,
    ProjectConfig,
    ProjectManifest,
    PublishResult,
    QualityReport,
    SceneType,
    StageHistoryEntry,
    Storyboard,
    utc_now,
)


class LifecycleError(Exception):
    """Base error for project lifecycle operations."""


class InvalidTransitionError(LifecycleError):
    """Raised when a lifecycle transition violates stage ordering or state rules."""


class MissingStageEvidenceError(LifecycleError):
    """Raised when attempting to complete a stage without required output evidence."""


class LifecycleRecoveryError(LifecycleError):
    """Raised when a project cannot be failed or resumed in its current state."""


NEXT_STAGE: dict[LifecycleStage, LifecycleStage] = {
    PIPELINE_STAGES[idx]: PIPELINE_STAGES[idx + 1]
    for idx in range(len(PIPELINE_STAGES) - 1)
}


def _non_empty_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return [
        path
        for path in sorted(directory.iterdir())
        if path.is_file() and path.stat().st_size > 0 and not path.name.startswith(".")
    ]


class LifecycleManager:
    """Validates and persists lifecycle transitions across files and SQLite."""

    def __init__(
        self,
        registry: ProjectRegistry,
        approval_manager: ApprovalManager | None = None,
    ) -> None:
        self.registry = registry
        self.approval_manager = approval_manager or ApprovalManager()

    @staticmethod
    def _load_project_files(project_dir: Path) -> tuple[ProjectConfig, ProjectManifest]:
        config_path = project_dir / PROJECT_CONFIG_FILENAME
        manifest_path = project_dir / PROJECT_MANIFEST_FILENAME
        config = ProjectConfig.model_validate(
            yaml.safe_load(config_path.read_text(encoding="utf-8"))
        )
        manifest = ProjectManifest.model_validate(
            json.loads(manifest_path.read_text(encoding="utf-8"))
        )
        return config, manifest

    @staticmethod
    def _save_project_files(
        project_dir: Path,
        config: ProjectConfig,
        manifest: ProjectManifest,
    ) -> None:
        config_path = project_dir / PROJECT_CONFIG_FILENAME
        manifest_path = project_dir / PROJECT_MANIFEST_FILENAME
        config_path.write_text(
            yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False),
            encoding="utf-8",
        )
        manifest_path.write_text(
            manifest.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

    def verify_stage_evidence(
        self,
        *,
        project_dir: Path,
        config: ProjectConfig,
        manifest: ProjectManifest,
        stage: LifecycleStage,
    ) -> list[str]:
        """Verify completion evidence for `stage` before advancing past it."""
        if stage == LifecycleStage.DRAFT:
            prompt_file = project_dir / ORIGINAL_PROMPT_FILENAME
            if not prompt_file.is_file():
                raise MissingStageEvidenceError(
                    f"Missing original prompt archive: {prompt_file}"
                )
            if prompt_file.read_text(encoding="utf-8") != config.creative.original_prompt:
                raise MissingStageEvidenceError(
                    "Original prompt file does not match project.yaml creative.original_prompt."
                )
            return [PROJECT_CONFIG_FILENAME, ORIGINAL_PROMPT_FILENAME]

        if stage == LifecycleStage.RESEARCH:
            files = _non_empty_files(project_dir / "research")
            if not files:
                raise MissingStageEvidenceError(
                    "Cannot complete 'research' stage without at least one non-empty file in research/."
                )
            return [str(files[0].relative_to(project_dir))]

        if stage == LifecycleStage.SCRIPT:
            files = _non_empty_files(project_dir / "script")
            if not files:
                raise MissingStageEvidenceError(
                    "Cannot complete 'script' stage without at least one non-empty file in script/."
                )
            return [str(files[0].relative_to(project_dir))]

        if stage == LifecycleStage.STORYBOARD:
            sb_path = project_dir / "storyboard" / "storyboard.json"
            if not sb_path.is_file():
                raise MissingStageEvidenceError(
                    f"Cannot complete 'storyboard' stage without {sb_path}."
                )
            try:
                Storyboard.model_validate(json.loads(sb_path.read_text(encoding="utf-8")))
            except Exception as exc:
                raise MissingStageEvidenceError(
                    f"Storyboard validation failed for {sb_path}: {exc}"
                ) from exc
            return ["storyboard/storyboard.json"]

        if stage == LifecycleStage.ASSETS:
            am_path = project_dir / ASSET_MANIFEST_FILENAME
            if not am_path.is_file():
                raise MissingStageEvidenceError(f"Missing asset manifest: {am_path}")
            asset_manifest = AssetManifest.model_validate(
                json.loads(am_path.read_text(encoding="utf-8"))
            )
            if not asset_manifest.assets:
                sb_path = project_dir / "storyboard" / "storyboard.json"
                requires_external = True
                if sb_path.is_file():
                    sb = Storyboard.model_validate(
                        json.loads(sb_path.read_text(encoding="utf-8"))
                    )
                    requires_external = any(
                        bool(scene.asset_refs)
                        or scene.scene_type == SceneType.IMAGE_SCENE
                        for scene in sb.scenes
                    )
                if requires_external:
                    raise MissingStageEvidenceError(
                        "Cannot complete 'assets' stage with zero registered assets."
                    )
            for asset in asset_manifest.assets:
                asset_file = project_dir / asset.relative_path
                if not asset_file.is_file():
                    raise MissingStageEvidenceError(
                        f"Registered asset file missing: {asset_file}"
                    )
                if compute_sha256(asset_file) != asset.sha256:
                    raise MissingStageEvidenceError(
                        f"Asset checksum mismatch for {asset.relative_path}"
                    )
            return [ASSET_MANIFEST_FILENAME]

        if stage == LifecycleStage.PRODUCTION:
            prod_files = _non_empty_files(project_dir / "production")
            if not prod_files or not config.production.assets_generated:
                raise MissingStageEvidenceError(
                    "Cannot complete 'production' stage without production artifacts and assets_generated=true."
                )
            return [str(prod_files[0].relative_to(project_dir))]

        if stage == LifecycleStage.AUDIO_GENERATION:
            am_path = project_dir / AUDIO_MANIFEST_FILENAME
            if not am_path.is_file():
                raise MissingStageEvidenceError(
                    f"Cannot complete 'audio_generation' stage without {am_path}."
                )
            audio_manifest = AudioProjectManifest.model_validate(
                json.loads(am_path.read_text(encoding="utf-8"))
            )
            if audio_manifest.audio_mode == "video_only":
                return [AUDIO_MANIFEST_FILENAME]
            if not config.production.audio_generated or not audio_manifest.mix_output:
                raise MissingStageEvidenceError(
                    "Cannot complete 'audio_generation' without audio_generated=true and mixed audio output."
                )
            mix_file = project_dir / audio_manifest.mix_output
            if not mix_file.is_file():
                raise MissingStageEvidenceError(f"Mixed audio file missing: {mix_file}")
            if audio_manifest.mix_checksum and compute_sha256(mix_file) != audio_manifest.mix_checksum:
                raise MissingStageEvidenceError("Mixed audio file checksum mismatch.")
            qa_path = project_dir / AUDIO_QA_REPORT_FILENAME
            if not qa_path.is_file():
                raise MissingStageEvidenceError(f"Missing audio QA report: {qa_path}")
            qa_report = AudioQualityReport.model_validate(
                json.loads(qa_path.read_text(encoding="utf-8"))
            )
            if not qa_report.passed:
                raise MissingStageEvidenceError("Audio QA report did not pass.")
            return [AUDIO_MANIFEST_FILENAME, audio_manifest.mix_output]

        if stage == LifecycleStage.RENDERING:
            render_files = _non_empty_files(project_dir / "renders")
            if not config.production.render_completed or not render_files:
                raise MissingStageEvidenceError(
                    "Cannot complete 'rendering' stage without render_completed=true and a file in renders/."
                )
            return [str(render_files[0].relative_to(project_dir))]

        if stage == LifecycleStage.QUALITY_CHECK:
            qa_path = project_dir / QUALITY_REPORT_FILENAME
            if not config.production.qa_passed or not qa_path.is_file():
                raise MissingStageEvidenceError(
                    "Cannot complete 'quality_check' stage without qa_passed=true and quality/qa_report.json."
                )
            qa_report = QualityReport.model_validate(
                json.loads(qa_path.read_text(encoding="utf-8"))
            )
            if not qa_report.passed:
                raise MissingStageEvidenceError("Quality report did not pass.")
            video_file = project_dir / qa_report.video_path
            if not video_file.is_file() or compute_sha256(video_file) != qa_report.video_checksum:
                raise MissingStageEvidenceError(
                    "Quality report video checksum does not match rendered video on disk."
                )
            return [QUALITY_REPORT_FILENAME]

        if stage == LifecycleStage.REVIEW:
            ledger, invalidations = self.approval_manager.reconcile_approvals(project_dir)
            if invalidations:
                raise MissingStageEvidenceError(
                    "Approval invalidations detected: " + "; ".join(invalidations)
                )
            video_rec = ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO)
            meta_rec = ledger.latest_for_stage(ApprovalStage.METADATA)
            if (
                video_rec is None
                or video_rec.status != ApprovalStatus.APPROVED
                or meta_rec is None
                or meta_rec.status != ApprovalStatus.APPROVED
            ):
                raise MissingStageEvidenceError(
                    "Cannot enter 'approved' stage without active approvals for both final_video and metadata."
                )
            metadata_file = project_dir / PUBLISHING_METADATA_FILENAME
            if not metadata_file.is_file():
                raise MissingStageEvidenceError(
                    f"Missing publishing metadata file: {metadata_file}"
                )
            return [video_rec.approval_id, meta_rec.approval_id]

        if stage == LifecycleStage.APPROVED:
            pub_result_path = project_dir / "publishing" / "publish_result.json"
            if not config.publishing.uploaded or not pub_result_path.is_file():
                raise MissingStageEvidenceError(
                    "Cannot transition to 'published' without uploaded=true and publishing/publish_result.json."
                )
            PublishResult.model_validate(
                json.loads(pub_result_path.read_text(encoding="utf-8"))
            )
            return ["publishing/publish_result.json"]

        raise InvalidTransitionError(f"Cannot advance out of stage '{stage.value}'.")

    def transition(
        self,
        *,
        project_id: str,
        target_stage: LifecycleStage,
        notes: str | None = None,
    ) -> ProjectManifest:
        """Advance a project to the next valid stage after checking completion evidence."""
        record = self.registry.get_project(project_id)
        project_dir = record.project_dir
        config, manifest = self._load_project_files(project_dir)
        current = manifest.lifecycle_status

        if current == LifecycleStage.FAILED:
            raise InvalidTransitionError(
                f"Project '{project_id}' is in 'failed' state (failed_stage={manifest.failed_stage}); "
                "resume it before transitioning."
            )
        if current == LifecycleStage.PUBLISHED:
            raise InvalidTransitionError(
                f"Project '{project_id}' is already 'published' and cannot transition."
            )
        if target_stage == LifecycleStage.FAILED:
            raise InvalidTransitionError("Use fail_stage() to record a stage failure.")

        expected_next = NEXT_STAGE.get(current)
        if expected_next != target_stage:
            raise InvalidTransitionError(
                f"Invalid transition from '{current.value}' to '{target_stage.value}'. "
                f"Expected next stage: '{expected_next.value if expected_next else 'none'}'."
            )

        evidence = self.verify_stage_evidence(
            project_dir=project_dir,
            config=config,
            manifest=manifest,
            stage=current,
        )

        # Reload config in case reconcile_approvals updated flags cleanly
        config, manifest = self._load_project_files(project_dir)
        now = utc_now()
        completed = list(manifest.completed_stages)
        if current not in completed:
            completed.append(current)

        entry = StageHistoryEntry(
            timestamp=now,
            from_stage=current,
            to_stage=target_stage,
            event_type="transition",
            notes=notes,
            evidence=evidence,
        )

        config.project.status = target_stage
        manifest = manifest.model_copy(
            update={
                "updated_at": now,
                "lifecycle_status": target_stage,
                "failed_stage": None,
                "completed_stages": completed,
                "stage_history": [*manifest.stage_history, entry],
            }
        )
        self._save_project_files(project_dir, config, manifest)
        self.registry.update_lifecycle(
            project_id=project_id,
            lifecycle_status=target_stage,
            failed_stage=None,
            updated_at=now,
            from_stage=current,
            event_type="transition",
            notes=notes,
        )
        return manifest

    def fail_stage(
        self,
        *,
        project_id: str,
        error_message: str,
        notes: str | None = None,
    ) -> ProjectManifest:
        """Record a failure at the current active stage while preserving history."""
        if not error_message.strip():
            raise LifecycleRecoveryError("error_message cannot be empty when failing a stage.")

        record = self.registry.get_project(project_id)
        project_dir = record.project_dir
        config, manifest = self._load_project_files(project_dir)
        current = manifest.lifecycle_status

        if current in (LifecycleStage.FAILED, LifecycleStage.PUBLISHED):
            raise LifecycleRecoveryError(
                f"Cannot mark stage failed when project is in '{current.value}' state."
            )

        now = utc_now()
        entry = StageHistoryEntry(
            timestamp=now,
            from_stage=current,
            to_stage=LifecycleStage.FAILED,
            event_type="failed",
            notes=notes,
            error_message=error_message,
        )
        config.project.status = LifecycleStage.FAILED
        manifest = manifest.model_copy(
            update={
                "updated_at": now,
                "lifecycle_status": LifecycleStage.FAILED,
                "failed_stage": current,
                "stage_history": [*manifest.stage_history, entry],
            }
        )
        self._save_project_files(project_dir, config, manifest)
        self.registry.update_lifecycle(
            project_id=project_id,
            lifecycle_status=LifecycleStage.FAILED,
            failed_stage=current,
            updated_at=now,
            from_stage=current,
            event_type="failed",
            notes=notes,
            error_message=error_message,
        )
        return manifest

    def resume_project(
        self,
        *,
        project_id: str,
        notes: str | None = None,
    ) -> ProjectManifest:
        """Resume a failed project at its failed stage, or confirm an active stage."""
        record = self.registry.get_project(project_id)
        project_dir = record.project_dir
        config, manifest = self._load_project_files(project_dir)
        current = manifest.lifecycle_status

        if current == LifecycleStage.PUBLISHED:
            raise LifecycleRecoveryError(
                f"Project '{project_id}' is already 'published' and does not need recovery."
            )

        now = utc_now()
        if current == LifecycleStage.FAILED:
            target = manifest.failed_stage
            if target is None:
                raise LifecycleRecoveryError(
                    f"Project '{project_id}' is 'failed' but has no recorded failed_stage."
                )
            entry = StageHistoryEntry(
                timestamp=now,
                from_stage=LifecycleStage.FAILED,
                to_stage=target,
                event_type="resumed",
                notes=notes or f"Resumed failed stage '{target.value}'.",
            )
            config.project.status = target
            manifest = manifest.model_copy(
                update={
                    "updated_at": now,
                    "lifecycle_status": target,
                    "failed_stage": None,
                    "stage_history": [*manifest.stage_history, entry],
                }
            )
            self._save_project_files(project_dir, config, manifest)
            self.registry.update_lifecycle(
                project_id=project_id,
                lifecycle_status=target,
                failed_stage=None,
                updated_at=now,
                from_stage=LifecycleStage.FAILED,
                event_type="resumed",
                notes=entry.notes,
            )
            return manifest

        # Resuming an active non-failed stage records a recovery checkpoint cleanly.
        entry = StageHistoryEntry(
            timestamp=now,
            from_stage=current,
            to_stage=current,
            event_type="resumed",
            notes=notes or f"Resumed active stage '{current.value}'.",
        )
        manifest = manifest.model_copy(
            update={
                "updated_at": now,
                "stage_history": [*manifest.stage_history, entry],
            }
        )
        self._save_project_files(project_dir, config, manifest)
        self.registry.update_lifecycle(
            project_id=project_id,
            lifecycle_status=current,
            failed_stage=None,
            updated_at=now,
            from_stage=current,
            event_type="resumed",
            notes=entry.notes,
        )
        return manifest
