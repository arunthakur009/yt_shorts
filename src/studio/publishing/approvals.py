"""Checksum-aware human approval management for video and metadata artifacts."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path

import yaml

from studio.config import APPROVAL_LEDGER_FILENAME, PROJECT_CONFIG_FILENAME
from studio.schemas import (
    ApprovalLedger,
    ApprovalRecord,
    ApprovalStage,
    ApprovalStatus,
    ProjectConfig,
    utc_now,
)


class ApprovalError(Exception):
    """Base error for approval workflow failures."""


def compute_sha256(file_path: Path) -> str:
    """Compute the lowercase hex SHA-256 checksum of a file."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ApprovalManager:
    """Manages checksum-bound approval records and automatic invalidation."""

    @staticmethod
    def load_ledger(project_dir: Path, project_id: str) -> ApprovalLedger:
        """Load the approval ledger from disk or initialize an empty one."""
        ledger_path = project_dir / APPROVAL_LEDGER_FILENAME
        if not ledger_path.is_file():
            return ApprovalLedger(project_id=project_id, updated_at=utc_now(), records=[])
        payload = json.loads(ledger_path.read_text(encoding="utf-8"))
        return ApprovalLedger.model_validate(payload)

    @staticmethod
    def save_ledger(project_dir: Path, ledger: ApprovalLedger) -> Path:
        """Persist the approval ledger to disk."""
        ledger_path = project_dir / APPROVAL_LEDGER_FILENAME
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.write_text(
            ledger.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        return ledger_path

    @staticmethod
    def _load_config(project_dir: Path) -> ProjectConfig:
        config_path = project_dir / PROJECT_CONFIG_FILENAME
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        return ProjectConfig.model_validate(raw)

    @staticmethod
    def _save_config(project_dir: Path, config: ProjectConfig) -> None:
        config_path = project_dir / PROJECT_CONFIG_FILENAME
        config_path.write_text(
            yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False),
            encoding="utf-8",
        )

    def approve_artifact(
        self,
        *,
        project_dir: Path,
        stage: ApprovalStage,
        artifact_rel_path: str,
        approved_by: str = "human_reviewer",
        notes: str | None = None,
        target_channel_id: str | None = None,
        target_video_id: str | None = None,
        target_visibility: str | None = None,
        scheduled_publish_at: datetime | None = None,
    ) -> ApprovalRecord:
        """Record explicit human approval bound to an artifact's SHA-256 checksum."""
        config = self._load_config(project_dir)
        target = (project_dir / artifact_rel_path).resolve()
        try:
            target.relative_to(project_dir.resolve())
        except ValueError as exc:
            raise ApprovalError(
                f"Approved artifact path must reside inside project directory: {artifact_rel_path}"
            ) from exc

        if not target.is_file():
            raise ApprovalError(
                f"Cannot approve missing artifact for stage '{stage.value}': {target}"
            )

        checksum = compute_sha256(target)
        ledger = self.load_ledger(project_dir, config.project.id)
        now = utc_now()

        prior_versions = [
            rec.approved_artifact_version for rec in ledger.records if rec.stage == stage
        ]
        next_version = (max(prior_versions) + 1) if prior_versions else 1

        # Supersede any prior active approval for the same stage
        updated_records: list[ApprovalRecord] = []
        for rec in ledger.records:
            if rec.stage == stage and rec.status == ApprovalStatus.APPROVED:
                updated_records.append(
                    rec.model_copy(
                        update={
                            "status": ApprovalStatus.INVALIDATED,
                            "invalidated_at": now,
                            "invalidation_reason": f"Superseded by approval version {next_version}",
                        }
                    )
                )
            else:
                updated_records.append(rec)

        new_record = ApprovalRecord(
            approval_id=f"apr-{stage.value}-{uuid.uuid4().hex[:8]}",
            project_id=config.project.id,
            stage=stage,
            artifact_path=artifact_rel_path,
            artifact_checksum=checksum,
            approved_artifact_version=next_version,
            approved_at=now,
            approved_by=approved_by,
            status=ApprovalStatus.APPROVED,
            notes=notes,
            target_channel_id=target_channel_id,
            target_video_id=target_video_id,
            target_visibility=target_visibility,
            scheduled_publish_at=scheduled_publish_at,
        )
        updated_records.append(new_record)
        ledger = ledger.model_copy(update={"updated_at": now, "records": updated_records})
        self.save_ledger(project_dir, ledger)

        if stage == ApprovalStage.FINAL_VIDEO:
            config.publishing.final_video_approved = True
        elif stage == ApprovalStage.METADATA:
            config.publishing.metadata_approved = True
        self._save_config(project_dir, config)
        return new_record

    def reconcile_approvals(self, project_dir: Path) -> tuple[ApprovalLedger, list[str]]:
        """Verify active approvals against disk checksums and invalidate stale ones."""
        config = self._load_config(project_dir)
        ledger = self.load_ledger(project_dir, config.project.id)
        now = utc_now()
        invalidation_messages: list[str] = []
        changed = False
        new_records: list[ApprovalRecord] = []

        for rec in ledger.records:
            if rec.status != ApprovalStatus.APPROVED:
                new_records.append(rec)
                continue

            artifact_file = project_dir / rec.artifact_path
            if not artifact_file.is_file():
                reason = f"Approved artifact missing: {rec.artifact_path}"
                invalidation_messages.append(reason)
                new_records.append(
                    rec.model_copy(
                        update={
                            "status": ApprovalStatus.INVALIDATED,
                            "invalidated_at": now,
                            "invalidation_reason": reason,
                        }
                    )
                )
                changed = True
                continue

            current_checksum = compute_sha256(artifact_file)
            if current_checksum != rec.artifact_checksum:
                reason = (
                    f"Artifact checksum changed for {rec.stage.value} ({rec.artifact_path}): "
                    f"approved {rec.artifact_checksum[:12]} != current {current_checksum[:12]}"
                )
                invalidation_messages.append(reason)
                new_records.append(
                    rec.model_copy(
                        update={
                            "status": ApprovalStatus.INVALIDATED,
                            "invalidated_at": now,
                            "invalidation_reason": reason,
                        }
                    )
                )
                changed = True
                continue

            if rec.stage == ApprovalStage.FINAL_VIDEO:
                audio_manifest_file = project_dir / "audio" / "audio_manifest.json"
                if audio_manifest_file.is_file():
                    try:
                        am_data = json.loads(audio_manifest_file.read_text(encoding="utf-8"))
                        drift_reasons: list[str] = []
                        for rel_item, recorded_sha in am_data.get("input_checksums", {}).items():
                            item_path = project_dir / rel_item
                            if not item_path.is_file():
                                drift_reasons.append(f"missing {rel_item}")
                            elif compute_sha256(item_path) != recorded_sha:
                                drift_reasons.append(f"modified {rel_item}")
                        if drift_reasons:
                            reason = "Audio input changed after final_video approval: " + ", ".join(drift_reasons)
                            invalidation_messages.append(reason)
                            new_records.append(
                                rec.model_copy(
                                    update={
                                        "status": ApprovalStatus.INVALIDATED,
                                        "invalidated_at": now,
                                        "invalidation_reason": reason,
                                    }
                                )
                            )
                            changed = True
                            continue
                    except Exception:
                        pass

            new_records.append(rec)

        active_video = any(
            r.stage == ApprovalStage.FINAL_VIDEO and r.status == ApprovalStatus.APPROVED
            for r in new_records
        )
        active_metadata = any(
            r.stage == ApprovalStage.METADATA and r.status == ApprovalStatus.APPROVED
            for r in new_records
        )

        # Cascade invalidation to release/schedule approvals if underlying video or metadata is no longer approved.
        release_stages = {
            ApprovalStage.PUBLIC_RELEASE,
            ApprovalStage.UNLISTED_RELEASE,
            ApprovalStage.SCHEDULED_PUBLICATION,
        }
        if not active_video or not active_metadata:
            cascaded_records: list[ApprovalRecord] = []
            for rec in new_records:
                if rec.stage in release_stages and rec.status == ApprovalStatus.APPROVED:
                    reason = (
                        f"Release approval '{rec.stage.value}' invalidated because underlying "
                        "final_video or metadata approval is missing/invalidated."
                    )
                    invalidation_messages.append(reason)
                    cascaded_records.append(
                        rec.model_copy(
                            update={
                                "status": ApprovalStatus.INVALIDATED,
                                "invalidated_at": now,
                                "invalidation_reason": reason,
                            }
                        )
                    )
                    changed = True
                else:
                    cascaded_records.append(rec)
            new_records = cascaded_records

        if changed:
            ledger = ledger.model_copy(update={"updated_at": now, "records": new_records})
            self.save_ledger(project_dir, ledger)

        if (
            config.publishing.final_video_approved != active_video
            or config.publishing.metadata_approved != active_metadata
        ):
            config.publishing.final_video_approved = active_video
            config.publishing.metadata_approved = active_metadata
            self._save_config(project_dir, config)

        return ledger, invalidation_messages

    def invalidate_if_artifact_replaced(
        self,
        project_dir: Path,
        stage: ApprovalStage,
        new_rel_path: str,
    ) -> list[str]:
        """Invalidate active approvals for `stage` if replaced by a different artifact path."""
        config = self._load_config(project_dir)
        ledger = self.load_ledger(project_dir, config.project.id)
        now = utc_now()
        messages: list[str] = []
        new_records: list[ApprovalRecord] = []
        changed = False

        for rec in ledger.records:
            if (
                rec.stage == stage
                and rec.status == ApprovalStatus.APPROVED
                and rec.artifact_path != new_rel_path
            ):
                reason = (
                    f"Approved {stage.value} ({rec.artifact_path}) replaced by new artifact ({new_rel_path})."
                )
                messages.append(reason)
                new_records.append(
                    rec.model_copy(
                        update={
                            "status": ApprovalStatus.INVALIDATED,
                            "invalidated_at": now,
                            "invalidation_reason": reason,
                        }
                    )
                )
                changed = True
            else:
                new_records.append(rec)

        if changed:
            ledger = ledger.model_copy(update={"updated_at": now, "records": new_records})
            self.save_ledger(project_dir, ledger)
            if stage == ApprovalStage.FINAL_VIDEO:
                config.publishing.final_video_approved = False
            elif stage == ApprovalStage.METADATA:
                config.publishing.metadata_approved = False
            self._save_config(project_dir, config)
            self.reconcile_approvals(project_dir)

        return messages
