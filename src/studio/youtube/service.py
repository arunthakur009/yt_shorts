"""Controlled YouTube publishing service with strict human approval gates."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import yaml
from PIL import Image

from studio.config import (
    PROJECT_CONFIG_FILENAME,
    PUBLISHING_HISTORY_FILENAME,
    PUBLISHING_METADATA_FILENAME,
    QUALITY_REPORT_FILENAME,
)
from studio.lifecycle import LifecycleManager
from studio.publishing.approvals import ApprovalManager, compute_sha256
from studio.publishing.policy import PublishingPolicy, PublishingRejectedError
from studio.registry import ProjectRegistry
from studio.schemas import (
    ApprovalRecord,
    ApprovalStage,
    ApprovalStatus,
    LifecycleStage,
    ProjectConfig,
    PublishResult,
    QualityReport,
    YouTubeMetadata,
    YouTubeVisibility,
    utc_now,
)
from studio.youtube.client import (
    DEFAULT_RESUMABLE_CHUNK_SIZE,
    YouTubeAPIError,
    YouTubeDataClient,
    YouTubeUploadUncertainError,
)
from studio.youtube.models import (
    ThumbnailValidationResult,
    UploadState,
    VerificationState,
    YouTubeChannelInfo,
    YouTubeHistoryLedger,
    YouTubePrepareSummary,
    YouTubePublishRecord,
    YouTubeVerificationResult,
)
from studio.youtube.oauth import YouTubeOAuthManager

MAX_THUMBNAIL_BYTES = 50 * 1024 * 1024  # 50 MiB general limit
MOVIES_THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB for category 30 (Movies)
MIN_THUMBNAIL_BYTES = 4


class YouTubePublishingError(Exception):
    """Base error for YouTube publishing orchestration."""


class DuplicateUploadPreventedError(YouTubePublishingError):
    """Raised when retrying would risk creating a duplicate YouTube video."""


def validate_thumbnail_file(
    *,
    project_dir: Path,
    thumbnail_rel_path: str,
    category_id: str = "27",
) -> ThumbnailValidationResult:
    """Validate thumbnail confinement, image format, dimensions, and API byte limits."""
    errors: list[str] = []
    warnings: list[str] = []
    resolved_dir = project_dir.resolve()
    candidate = (resolved_dir / thumbnail_rel_path).resolve()
    try:
        candidate.relative_to(resolved_dir)
    except ValueError:
        return ThumbnailValidationResult(
            valid=False,
            path=thumbnail_rel_path,
            errors=[f"Thumbnail path must remain inside project directory: {thumbnail_rel_path}"],
        )

    if not candidate.is_file():
        return ThumbnailValidationResult(
            valid=False,
            path=thumbnail_rel_path,
            errors=[f"Thumbnail file does not exist: {thumbnail_rel_path}"],
        )

    size_bytes = candidate.stat().st_size
    max_limit = MOVIES_THUMBNAIL_MAX_BYTES if category_id == "30" else MAX_THUMBNAIL_BYTES
    if size_bytes < MIN_THUMBNAIL_BYTES:
        errors.append(f"Thumbnail file too small ({size_bytes} bytes; minimum {MIN_THUMBNAIL_BYTES}).")
    if size_bytes > max_limit:
        errors.append(
            f"Thumbnail exceeds YouTube size limit ({size_bytes} bytes > {max_limit} bytes)."
        )

    width: int | None = None
    height: int | None = None
    mime_type: str | None = None
    try:
        with Image.open(candidate) as img:
            img_format = (img.format or "").upper()
            width, height = img.size
            if img_format == "JPEG":
                mime_type = "image/jpeg"
            elif img_format == "PNG":
                mime_type = "image/png"
            else:
                errors.append(
                    f"Unsupported thumbnail format '{img_format or 'unknown'}'; use JPEG or PNG."
                )
    except Exception as exc:
        errors.append(f"Unreadable thumbnail image '{thumbnail_rel_path}': {exc}")

    if width is not None and height is not None:
        if width < 360 or height < 360:
            errors.append(f"Thumbnail dimensions {width}x{height} are below 360px minimum.")
        if width * 16 != height * 9:
            warnings.append(
                f"Thumbnail aspect ratio {width}x{height} is not 9:16 portrait; "
                "YouTube Shorts center-crops custom thumbnails to 9:16."
            )

    return ThumbnailValidationResult(
        valid=len(errors) == 0,
        path=thumbnail_rel_path,
        mime_type=mime_type,
        width=width,
        height=height,
        size_bytes=size_bytes,
        errors=errors,
        warnings=warnings,
    )


class YouTubePublishingService:
    """Orchestrates prepared metadata, human approvals, upload, verification, and history."""

    def __init__(
        self,
        *,
        registry: ProjectRegistry,
        approval_manager: ApprovalManager | None = None,
        policy: PublishingPolicy | None = None,
        oauth_manager: YouTubeOAuthManager | None = None,
        api_client: YouTubeDataClient | None = None,
        chunk_size: int = DEFAULT_RESUMABLE_CHUNK_SIZE,
    ) -> None:
        self.registry = registry
        self.approval_manager = approval_manager or ApprovalManager()
        self.policy = policy or PublishingPolicy(approval_manager=self.approval_manager)
        self.lifecycle = LifecycleManager(
            registry=self.registry,
            approval_manager=self.approval_manager,
        )
        self.oauth_manager = oauth_manager or YouTubeOAuthManager()
        self.api_client = api_client or YouTubeDataClient()
        self.chunk_size = chunk_size

    def _project_dir(self, project_id: str) -> Path:
        return self.registry.get_project(project_id).project_dir

    @staticmethod
    def _load_config(project_dir: Path) -> ProjectConfig:
        raw = yaml.safe_load((project_dir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
        return ProjectConfig.model_validate(raw)

    @staticmethod
    def _save_config(project_dir: Path, config: ProjectConfig) -> None:
        (project_dir / PROJECT_CONFIG_FILENAME).write_text(
            yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False),
            encoding="utf-8",
        )

    @staticmethod
    def _resolve_inside_project(project_dir: Path, rel_path: str) -> Path:
        root = project_dir.resolve()
        candidate = (root / rel_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise YouTubePublishingError(
                f"Path must reside inside project directory: {rel_path}"
            ) from exc
        return candidate

    def resolve_render_artifact(
        self,
        project_dir: Path,
        *,
        render_version: str | None = None,
    ) -> tuple[str, str, Path]:
        """Resolve an approved/QA-checked rendered video under renders/ without inventing paths."""
        qa_path = project_dir / QUALITY_REPORT_FILENAME
        qa_report: QualityReport | None = None
        if qa_path.is_file():
            qa_report = QualityReport.model_validate(
                json.loads(qa_path.read_text(encoding="utf-8"))
            )

        if render_version is not None:
            rel_path = f"renders/final_{render_version}.mp4"
            version_tag = render_version
        elif qa_report is not None:
            rel_path = qa_report.video_path
            stem = Path(rel_path).stem
            version_tag = stem[len("final_") :] if stem.startswith("final_") else stem
        else:
            candidates = sorted((project_dir / "renders").glob("final_*.mp4"))
            if not candidates:
                raise YouTubePublishingError(
                    f"No final rendered video found under {project_dir / 'renders'}. Render first."
                )
            chosen = candidates[-1]
            rel_path = str(chosen.relative_to(project_dir))
            version_tag = chosen.stem[len("final_") :]

        video_file = self._resolve_inside_project(project_dir, rel_path)
        renders_root = (project_dir / "renders").resolve()
        try:
            video_file.relative_to(renders_root)
        except ValueError as exc:
            raise YouTubePublishingError(
                f"Refusing to publish file outside renders/: {rel_path}"
            ) from exc
        if video_file.name.startswith("preview_"):
            raise YouTubePublishingError(
                f"Preview render '{rel_path}' cannot be published to YouTube; render a final video."
            )
        if not video_file.is_file() or video_file.stat().st_size == 0:
            raise YouTubePublishingError(f"Rendered video missing or empty: {video_file}")
        return version_tag, rel_path, video_file

    def _build_default_metadata(
        self,
        *,
        project_dir: Path,
        config: ProjectConfig,
    ) -> YouTubeMetadata:
        """Build conservative private metadata strictly from existing project artifacts."""
        title = config.project.title[:100].replace("<", "").replace(">", "").strip()
        if not title:
            title = config.project.id

        desc_parts: list[str] = [config.project.title]
        script_json = project_dir / "creative" / "script.json"
        if script_json.is_file():
            try:
                script_data = json.loads(script_json.read_text(encoding="utf-8"))
                hook = str(script_data.get("hook") or "").strip()
                conclusion = str(script_data.get("conclusion") or "").strip()
                if hook and conclusion and hook != conclusion:
                    desc_parts.append(f"{hook} {conclusion}")
                elif hook:
                    desc_parts.append(hook)
            except Exception:
                pass
        description = "\n\n".join(desc_parts).replace("<", "").replace(">", "")[:5000]

        tags = ["Shorts", "BeyondTheUnknown"]
        style = config.creative.visual_style.value
        if style not in tags:
            tags.append(style)

        return YouTubeMetadata(
            title=title,
            description=description,
            tags=tags,
            category_id="27",
            visibility=YouTubeVisibility.PRIVATE,
            made_for_kids=False,
        )

    def _load_or_init_metadata(
        self,
        *,
        project_dir: Path,
        config: ProjectConfig,
        initialize_if_missing: bool = False,
    ) -> tuple[YouTubeMetadata, str]:
        meta_path = project_dir / PUBLISHING_METADATA_FILENAME
        if meta_path.is_file():
            meta = YouTubeMetadata.model_validate(
                json.loads(meta_path.read_text(encoding="utf-8"))
            )
            return meta, compute_sha256(meta_path)
        if not initialize_if_missing:
            raise YouTubePublishingError(
                f"Publishing metadata missing at {meta_path}. Run 'studio youtube prepare {config.project.id}'."
            )
        meta = self._build_default_metadata(project_dir=project_dir, config=config)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(meta.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return meta, compute_sha256(meta_path)

    def _load_history_ledger(self, project_dir: Path, project_id: str) -> YouTubeHistoryLedger:
        history_path = project_dir / PUBLISHING_HISTORY_FILENAME
        if not history_path.is_file():
            return YouTubeHistoryLedger(project_id=project_id, updated_at=utc_now(), attempts=[])
        return YouTubeHistoryLedger.model_validate(
            json.loads(history_path.read_text(encoding="utf-8"))
        )

    def _save_history_ledger(self, project_dir: Path, ledger: YouTubeHistoryLedger) -> Path:
        history_path = project_dir / PUBLISHING_HISTORY_FILENAME
        history_path.parent.mkdir(parents=True, exist_ok=True)
        history_path.write_text(ledger.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return history_path

    def _persist_attempt(self, project_dir: Path, record: YouTubePublishRecord, *, is_new: bool) -> None:
        row_payload: dict[str, object] = {
            "attempt_id": record.attempt_id,
            "project_id": record.project_id,
            "render_version": record.render_version,
            "video_path": record.video_path,
            "video_checksum": record.video_checksum,
            "metadata_checksum": record.metadata_checksum,
            "metadata_snapshot": record.metadata_snapshot.model_dump_json(),
            "channel_id": record.channel_id,
            "channel_title": record.channel_title,
            "youtube_video_id": record.youtube_video_id,
            "youtube_url": record.youtube_url,
            "privacy_status": record.privacy_status.value,
            "upload_state": record.upload_state.value,
            "session_uri": record.session_uri,
            "bytes_uploaded": record.bytes_uploaded,
            "total_bytes": record.total_bytes,
            "verification_state": record.verification_state.value,
            "scheduled_publish_at": (
                record.scheduled_publish_at.isoformat() if record.scheduled_publish_at else None
            ),
            "approval_ids_json": json.dumps(record.approval_ids),
            "retry_count": record.retry_count,
            "error_message": record.error_message,
            "started_at": record.started_at.isoformat(),
            "completed_at": record.completed_at.isoformat() if record.completed_at else None,
            "updated_at": record.updated_at.isoformat(),
        }
        if is_new:
            self.registry.record_youtube_publication(row_payload)
        else:
            update_keys = {k: v for k, v in row_payload.items() if k not in {"attempt_id", "project_id", "render_version", "video_path", "video_checksum", "started_at"}}
            self.registry.update_youtube_publication(record.attempt_id, update_keys)

        ledger = self._load_history_ledger(project_dir, record.project_id)
        # SQLite has no thumbnail/playlist columns; carry those outcomes over from the ledger.
        prior = next((a for a in ledger.attempts if a.attempt_id == record.attempt_id), None)
        if prior is not None:
            carried = ("thumbnail_applied", "thumbnail_note", "playlist_added", "playlist_note")
            record = record.model_copy(
                update={k: getattr(prior, k) for k in carried if getattr(record, k) is None}
            )
        updated_attempts = [a for a in ledger.attempts if a.attempt_id != record.attempt_id]
        updated_attempts.append(record)
        updated_attempts.sort(key=lambda a: a.started_at)
        self._save_history_ledger(
            project_dir,
            ledger.model_copy(update={"updated_at": utc_now(), "attempts": updated_attempts}),
        )

    def _current_channel_best_effort(self) -> YouTubeChannelInfo | None:
        acct = self.oauth_manager.status(verify_live=False)
        return acct.channel if acct.connected else None

    def prepare(
        self,
        project_id: str,
        *,
        render_version: str | None = None,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        category_id: str | None = None,
        thumbnail_path: str | None = None,
        playlist_id: str | None = None,
        made_for_kids: bool | None = None,
    ) -> YouTubePrepareSummary:
        """Prepare or inspect YouTube upload metadata & render readiness without approving or uploading."""
        project_dir = self._project_dir(project_id)
        config = self._load_config(project_dir)
        version_tag, video_rel, video_file = self.resolve_render_artifact(
            project_dir, render_version=render_version
        )
        video_sha = compute_sha256(video_file)

        meta, meta_sha = self._load_or_init_metadata(
            project_dir=project_dir, config=config, initialize_if_missing=True
        )
        updates: dict[str, Any] = {}
        if title is not None:
            updates["title"] = title
        if description is not None:
            updates["description"] = description
        if tags is not None:
            updates["tags"] = tags
        if category_id is not None:
            updates["category_id"] = category_id
        if thumbnail_path is not None:
            updates["thumbnail_path"] = thumbnail_path
        if playlist_id is not None:
            updates["playlist_id"] = playlist_id
        if made_for_kids is not None:
            updates["made_for_kids"] = made_for_kids

        if updates:
            meta = YouTubeMetadata.model_validate({**meta.model_dump(mode="python"), **updates})
            meta_file = project_dir / PUBLISHING_METADATA_FILENAME
            meta_file.write_text(meta.model_dump_json(indent=2) + "\n", encoding="utf-8")
            meta_sha = compute_sha256(meta_file)

        ledger, warnings = self.approval_manager.reconcile_approvals(project_dir)
        config = self._load_config(project_dir)

        qa_passed = False
        qa_path = project_dir / QUALITY_REPORT_FILENAME
        if qa_path.is_file() and config.production.qa_passed:
            qa = QualityReport.model_validate(json.loads(qa_path.read_text(encoding="utf-8")))
            qa_passed = qa.passed and qa.video_checksum == video_sha
            if not qa_passed:
                warnings.append("Quality report failed or does not match resolved render checksum.")
        else:
            warnings.append("Project has not passed video quality check yet.")

        thumb_val: ThumbnailValidationResult | None = None
        if meta.thumbnail_path:
            thumb_val = validate_thumbnail_file(
                project_dir=project_dir,
                thumbnail_rel_path=meta.thumbnail_path,
                category_id=meta.category_id,
            )
            if not thumb_val.valid:
                warnings.extend(thumb_val.errors)
            warnings.extend(thumb_val.warnings)

        release_stages = {
            ApprovalStage.PUBLIC_RELEASE,
            ApprovalStage.UNLISTED_RELEASE,
            ApprovalStage.SCHEDULED_PUBLICATION,
        }
        active_releases = [
            f"{rec.stage.value} ({rec.approval_id})"
            for rec in ledger.records
            if rec.stage in release_stages and rec.status == ApprovalStatus.APPROVED
        ]

        return YouTubePrepareSummary(
            project_id=project_id,
            title=meta.title,
            lifecycle_status=config.project.status.value,
            render_version=version_tag,
            video_path=video_rel,
            video_checksum=video_sha,
            metadata_path=PUBLISHING_METADATA_FILENAME,
            metadata=meta,
            metadata_checksum=meta_sha,
            qa_passed=qa_passed,
            final_video_approved=config.publishing.final_video_approved,
            metadata_approved=config.publishing.metadata_approved,
            release_approvals=active_releases,
            thumbnail_validation=thumb_val,
            target_channel=self._current_channel_best_effort(),
            warnings=warnings,
        )

    def get_metadata(self, project_id: str) -> tuple[YouTubeMetadata, str]:
        project_dir = self._project_dir(project_id)
        config = self._load_config(project_dir)
        return self._load_or_init_metadata(
            project_dir=project_dir, config=config, initialize_if_missing=False
        )

    def update_metadata(
        self,
        project_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        category_id: str | None = None,
        thumbnail_path: str | None = None,
        playlist_id: str | None = None,
        made_for_kids: bool | None = None,
        clear_thumbnail: bool = False,
        clear_playlist: bool = False,
    ) -> YouTubePrepareSummary:
        """Update publishing/metadata.json safely and invalidate stale approvals automatically."""
        project_dir = self._project_dir(project_id)
        config = self._load_config(project_dir)
        meta, _ = self._load_or_init_metadata(
            project_dir=project_dir, config=config, initialize_if_missing=True
        )
        data = meta.model_dump(mode="python")
        if title is not None:
            data["title"] = title
        if description is not None:
            data["description"] = description
        if tags is not None:
            data["tags"] = tags
        if category_id is not None:
            data["category_id"] = category_id
        if thumbnail_path is not None:
            data["thumbnail_path"] = thumbnail_path
        if clear_thumbnail:
            data["thumbnail_path"] = None
        if playlist_id is not None:
            data["playlist_id"] = playlist_id
        if clear_playlist:
            data["playlist_id"] = None
        if made_for_kids is not None:
            data["made_for_kids"] = made_for_kids

        validated = YouTubeMetadata.model_validate(data)
        meta_file = project_dir / PUBLISHING_METADATA_FILENAME
        meta_file.write_text(validated.model_dump_json(indent=2) + "\n", encoding="utf-8")
        self.approval_manager.reconcile_approvals(project_dir)
        return self.prepare(project_id)

    def approve_upload(
        self,
        project_id: str,
        *,
        approved_by: str = "human_reviewer",
        notes: str | None = None,
        render_version: str | None = None,
    ) -> tuple[ApprovalRecord, ApprovalRecord]:
        """Record checksum-bound explicit human approval for final_video and private metadata."""
        project_dir = self._project_dir(project_id)
        config = self._load_config(project_dir)
        if config.project.status not in {LifecycleStage.REVIEW, LifecycleStage.APPROVED}:
            raise PublishingRejectedError(
                f"Project '{project_id}' is at '{config.project.status.value}'; reach 'review' before approving."
            )

        _, video_rel, video_file = self.resolve_render_artifact(
            project_dir, render_version=render_version
        )
        video_sha = compute_sha256(video_file)

        qa_path = project_dir / QUALITY_REPORT_FILENAME
        if not config.production.qa_passed or not qa_path.is_file():
            raise PublishingRejectedError("Cannot approve upload without a passing QA report.")
        qa = QualityReport.model_validate(json.loads(qa_path.read_text(encoding="utf-8")))
        if not qa.passed or qa.video_checksum != video_sha:
            raise PublishingRejectedError(
                "QA report does not match the current video artifact checksum."
            )

        meta, _ = self._load_or_init_metadata(
            project_dir=project_dir, config=config, initialize_if_missing=False
        )
        if meta.visibility != YouTubeVisibility.PRIVATE:
            raise PublishingRejectedError(
                "Initial upload metadata visibility must be 'private'. Use separate publication approval for public/unlisted release."
            )
        if meta.thumbnail_path:
            tval = validate_thumbnail_file(
                project_dir=project_dir,
                thumbnail_rel_path=meta.thumbnail_path,
                category_id=meta.category_id,
            )
            if not tval.valid:
                raise PublishingRejectedError("Invalid thumbnail: " + "; ".join(tval.errors))

        channel = self._current_channel_best_effort()
        channel_id = channel.channel_id if channel else None

        vid_rec = self.approval_manager.approve_artifact(
            project_dir=project_dir,
            stage=ApprovalStage.FINAL_VIDEO,
            artifact_rel_path=video_rel,
            approved_by=approved_by,
            notes=notes,
            target_channel_id=channel_id,
            target_visibility=YouTubeVisibility.PRIVATE.value,
        )
        meta_rec = self.approval_manager.approve_artifact(
            project_dir=project_dir,
            stage=ApprovalStage.METADATA,
            artifact_rel_path=PUBLISHING_METADATA_FILENAME,
            approved_by=approved_by,
            notes=notes,
            target_channel_id=channel_id,
            target_visibility=YouTubeVisibility.PRIVATE.value,
        )
        return vid_rec, meta_rec

    def approve_publication(
        self,
        project_id: str,
        *,
        visibility: YouTubeVisibility,
        approved_by: str = "human_reviewer",
        notes: str | None = None,
        youtube_video_id: str | None = None,
    ) -> ApprovalRecord:
        """Record a separate explicit approval for public or unlisted visibility."""
        if visibility not in {YouTubeVisibility.PUBLIC, YouTubeVisibility.UNLISTED}:
            raise PublishingRejectedError(
                "Publication approval applies only to 'public' or 'unlisted' visibility."
            )
        project_dir = self._project_dir(project_id)
        ledger, invalidations = self.approval_manager.reconcile_approvals(project_dir)
        if invalidations:
            raise PublishingRejectedError("Stale approvals detected: " + "; ".join(invalidations))
        vid_apr = ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO)
        meta_apr = ledger.latest_for_stage(ApprovalStage.METADATA)
        if (
            vid_apr is None
            or vid_apr.status != ApprovalStatus.APPROVED
            or meta_apr is None
            or meta_apr.status != ApprovalStatus.APPROVED
        ):
            raise PublishingRejectedError(
                "Active final_video and metadata approvals are required before approving public/unlisted release."
            )

        target_vid = youtube_video_id
        if target_vid is None:
            latest = self.get_latest_attempt(project_id)
            if latest is not None:
                target_vid = latest.youtube_video_id

        channel = self._current_channel_best_effort()
        stage = (
            ApprovalStage.PUBLIC_RELEASE
            if visibility == YouTubeVisibility.PUBLIC
            else ApprovalStage.UNLISTED_RELEASE
        )
        return self.approval_manager.approve_artifact(
            project_dir=project_dir,
            stage=stage,
            artifact_rel_path=vid_apr.artifact_path,
            approved_by=approved_by,
            notes=notes,
            target_channel_id=channel.channel_id if channel else None,
            target_video_id=target_vid,
            target_visibility=visibility.value,
        )

    def approve_schedule(
        self,
        project_id: str,
        *,
        publish_at: datetime,
        approved_by: str = "human_reviewer",
        notes: str | None = None,
        youtube_video_id: str | None = None,
    ) -> ApprovalRecord:
        """Record a separate explicit approval for scheduled publication at an exact timestamp."""
        if publish_at.tzinfo is None:
            raise PublishingRejectedError(
                "Scheduled publish timestamp must include an explicit timezone."
            )
        utc_ts = publish_at.astimezone(timezone.utc)
        if utc_ts <= utc_now() + timedelta(seconds=60):
            raise PublishingRejectedError(
                "Scheduled publish timestamp must be at least 60 seconds in the future."
            )

        project_dir = self._project_dir(project_id)
        ledger, invalidations = self.approval_manager.reconcile_approvals(project_dir)
        if invalidations:
            raise PublishingRejectedError("Stale approvals detected: " + "; ".join(invalidations))
        vid_apr = ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO)
        meta_apr = ledger.latest_for_stage(ApprovalStage.METADATA)
        if (
            vid_apr is None
            or vid_apr.status != ApprovalStatus.APPROVED
            or meta_apr is None
            or meta_apr.status != ApprovalStatus.APPROVED
        ):
            raise PublishingRejectedError(
                "Active final_video and metadata approvals are required before approving scheduled publication."
            )

        target_vid = youtube_video_id
        if target_vid is None:
            latest = self.get_latest_attempt(project_id)
            if latest is not None:
                target_vid = latest.youtube_video_id

        channel = self._current_channel_best_effort()
        return self.approval_manager.approve_artifact(
            project_dir=project_dir,
            stage=ApprovalStage.SCHEDULED_PUBLICATION,
            artifact_rel_path=vid_apr.artifact_path,
            approved_by=approved_by,
            notes=notes,
            target_channel_id=channel.channel_id if channel else None,
            target_video_id=target_vid,
            target_visibility=YouTubeVisibility.PRIVATE.value,
            scheduled_publish_at=utc_ts,
        )

    def _row_to_record(self, row: dict[str, object]) -> YouTubePublishRecord:
        sched_raw = row.get("scheduled_publish_at")
        comp_raw = row.get("completed_at")
        return YouTubePublishRecord(
            attempt_id=str(row["attempt_id"]),
            project_id=str(row["project_id"]),
            render_version=str(row["render_version"]),
            video_path=str(row["video_path"]),
            video_checksum=str(row["video_checksum"]),
            metadata_checksum=str(row["metadata_checksum"]),
            metadata_snapshot=YouTubeMetadata.model_validate(
                json.loads(str(row["metadata_snapshot"]))
            ),
            channel_id=str(row["channel_id"]) if row.get("channel_id") else None,
            channel_title=str(row["channel_title"]) if row.get("channel_title") else None,
            youtube_video_id=str(row["youtube_video_id"]) if row.get("youtube_video_id") else None,
            youtube_url=str(row["youtube_url"]) if row.get("youtube_url") else None,
            privacy_status=YouTubeVisibility(str(row["privacy_status"])),
            upload_state=UploadState(str(row["upload_state"])),
            session_uri=str(row["session_uri"]) if row.get("session_uri") else None,
            bytes_uploaded=int(row.get("bytes_uploaded") or 0),
            total_bytes=int(row.get("total_bytes") or 0),
            verification_state=VerificationState(str(row.get("verification_state") or "pending")),
            scheduled_publish_at=(
                datetime.fromisoformat(str(sched_raw)) if sched_raw else None
            ),
            approval_ids=json.loads(str(row.get("approval_ids_json") or "[]")),
            retry_count=int(row.get("retry_count") or 0),
            error_message=str(row["error_message"]) if row.get("error_message") else None,
            started_at=datetime.fromisoformat(str(row["started_at"])),
            completed_at=datetime.fromisoformat(str(comp_raw)) if comp_raw else None,
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    def list_history(self, project_id: str) -> list[YouTubePublishRecord]:
        """Return persistent publishing history rows synchronized from SQLite."""
        self.registry.get_project(project_id)
        rows = self.registry.list_youtube_publications(project_id)
        return [self._row_to_record(r) for r in rows]

    def get_latest_attempt(
        self,
        project_id: str,
        *,
        attempt_id: str | None = None,
    ) -> YouTubePublishRecord | None:
        if attempt_id is not None:
            row = self.registry.get_youtube_publication(attempt_id)
            if row is None or str(row["project_id"]) != project_id:
                raise YouTubePublishingError(
                    f"YouTube upload attempt '{attempt_id}' not found for '{project_id}'."
                )
            return self._row_to_record(row)
        history = self.list_history(project_id)
        return history[-1] if history else None

    def upload(
        self,
        project_id: str,
        *,
        privacy: YouTubeVisibility = YouTubeVisibility.PRIVATE,
        render_version: str | None = None,
        resume: bool = True,
        force_new: bool = False,
        on_chunk_progress: Callable[[int, int], None] | None = None,
    ) -> YouTubePublishRecord:
        """Upload an approved, QA-passed final render via official resumable upload."""
        project_dir = self._project_dir(project_id)
        config = self._load_config(project_dir)
        if config.project.status not in {
            LifecycleStage.REVIEW,
            LifecycleStage.APPROVED,
            LifecycleStage.PUBLISHED,
        }:
            raise PublishingRejectedError(
                f"Project '{project_id}' is at lifecycle stage '{config.project.status.value}'; "
                "must reach 'review' before uploading."
            )

        version_tag, video_rel, video_file = self.resolve_render_artifact(
            project_dir, render_version=render_version
        )
        publish_req = self.policy.validate_ready_to_publish(
            project_dir=project_dir,
            video_rel_path=video_rel,
            metadata_rel_path=PUBLISHING_METADATA_FILENAME,
        )

        # Enforce strict private-by-default upload rule
        if privacy != YouTubeVisibility.PRIVATE:
            ledger_check, _ = self.approval_manager.reconcile_approvals(project_dir)
            needed_stage = (
                ApprovalStage.PUBLIC_RELEASE
                if privacy == YouTubeVisibility.PUBLIC
                else ApprovalStage.UNLISTED_RELEASE
            )
            rel_rec = ledger_check.latest_for_stage(needed_stage)
            if (
                rel_rec is None
                or rel_rec.status != ApprovalStatus.APPROVED
                or rel_rec.artifact_checksum != publish_req.video_checksum
            ):
                raise PublishingRejectedError(
                    f"Cannot upload directly with privacy='{privacy.value}' without an explicit "
                    f"'{needed_stage.value}' approval bound to current render checksum. Default is 'private'."
                )

        if publish_req.metadata.thumbnail_path:
            thumb_val = validate_thumbnail_file(
                project_dir=project_dir,
                thumbnail_rel_path=publish_req.metadata.thumbnail_path,
                category_id=publish_req.metadata.category_id,
            )
            if not thumb_val.valid:
                raise PublishingRejectedError(
                    "Invalid thumbnail: " + "; ".join(thumb_val.errors)
                )

        access_token, token_record = self.oauth_manager.get_valid_access_token()
        channel = self.api_client.get_my_channel(access_token)
        if token_record.channel is None or token_record.channel.channel_id != channel.channel_id:
            self.oauth_manager.save_token(token_record.model_copy(update={"channel": channel}))

        ledger, _ = self.approval_manager.reconcile_approvals(project_dir)
        vid_apr = ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO)
        meta_apr = ledger.latest_for_stage(ApprovalStage.METADATA)
        approval_ids = [r.approval_id for r in (vid_apr, meta_apr) if r is not None]
        for rec in (vid_apr, meta_apr):
            if rec is None or rec.target_channel_id != channel.channel_id:
                bound = rec.target_channel_id if rec else None
                raise PublishingRejectedError(
                    f"Upload approval is bound to channel '{bound or 'none'}', but the connected channel is "
                    f"'{channel.title}' ({channel.channel_id}). Re-run 'studio youtube approve {project_id}'."
                )
            if rec.target_visibility != YouTubeVisibility.PRIVATE.value:
                raise PublishingRejectedError(
                    f"Approval '{rec.approval_id}' does not authorize a private YouTube upload. "
                    f"Re-run 'studio youtube approve {project_id}'."
                )

        # Duplicate upload prevention & uncertain/interrupted recovery
        total_bytes = video_file.stat().st_size
        existing = self.list_history(project_id)
        matching_same_video = [
            rec
            for rec in existing
            if rec.video_checksum == publish_req.video_checksum
            and (rec.channel_id in {None, channel.channel_id})
        ]

        resumable_attempt: YouTubePublishRecord | None = None
        for rec in reversed(matching_same_video):
            # A known video ID means the video exists remotely, whatever happened afterwards.
            if (
                rec.youtube_video_id
                or rec.upload_state
                in {
                    UploadState.COMPLETED,
                    UploadState.VERIFIED,
                    UploadState.SCHEDULED,
                    UploadState.PUBLISHED,
                }
            ) and not force_new:
                raise DuplicateUploadPreventedError(
                    f"Duplicate upload blocked: checksum {publish_req.video_checksum[:12]} is already "
                    f"uploaded as YouTube video '{rec.youtube_video_id}' (attempt {rec.attempt_id}). "
                    "Pass --force-new only if you intentionally want a second upload."
                )
            if rec.upload_state in {UploadState.IN_PROGRESS, UploadState.UNCERTAIN}:
                if not resume and not force_new:
                    raise DuplicateUploadPreventedError(
                        f"Previous upload attempt '{rec.attempt_id}' ended in state '{rec.upload_state.value}'. "
                        "Resume it rather than risking a duplicate upload."
                    )
                if resume and rec.session_uri:
                    resumable_attempt = rec
                    break
                if rec.upload_state == UploadState.UNCERTAIN and not force_new:
                    raise DuplicateUploadPreventedError(
                        f"Previous attempt '{rec.attempt_id}' has uncertain outcome without a resumable session URI. "
                        "Verify channel studio before retrying with --force-new."
                    )

        upload_meta = publish_req.metadata.model_copy(update={"visibility": privacy})
        now = utc_now()

        if resumable_attempt is not None and resumable_attempt.session_uri:
            attempt = resumable_attempt
            state, offset, payload = self.api_client.probe_resumable_status(
                session_uri=resumable_attempt.session_uri,
                total_bytes=total_bytes,
                access_token=access_token,
            )
            if state == "completed" and payload is not None:
                return self._finalize_upload_success(
                    project_dir=project_dir,
                    attempt=attempt.model_copy(update={"retry_count": attempt.retry_count + 1}),
                    video_payload=payload,
                    access_token=access_token,
                    metadata=attempt.metadata_snapshot,
                )
            if state == "incomplete":
                if (
                    attempt.metadata_checksum != publish_req.metadata_checksum
                    or attempt.privacy_status != privacy
                ):
                    raise DuplicateUploadPreventedError(
                        f"Attempt '{attempt.attempt_id}' was started with different metadata or privacy, which "
                        "its session would still apply. Restore and re-approve the original metadata to resume."
                    )
                attempt = attempt.model_copy(
                    update={
                        "upload_state": UploadState.IN_PROGRESS,
                        "bytes_uploaded": offset,
                        "retry_count": attempt.retry_count + 1,
                        "error_message": None,
                        "updated_at": now,
                    }
                )
                self._persist_attempt(project_dir, attempt, is_new=False)
                start_offset = offset
            else:
                # Progress is persisted after every chunk, so the final chunk can only have been
                # sent if at most one chunk was still outstanding. Then a video may exist: stop.
                if (
                    attempt.upload_state == UploadState.UNCERTAIN
                    or attempt.bytes_uploaded + self.chunk_size >= total_bytes
                ):
                    msg = (
                        "Upload session expired and its final outcome is unknown. Check YouTube Studio for "
                        "the video; no new upload session was started."
                    )
                    self._persist_attempt(
                        project_dir,
                        attempt.model_copy(
                            update={
                                "upload_state": UploadState.UNCERTAIN,
                                "session_uri": None,
                                "error_message": msg,
                                "updated_at": now,
                            }
                        ),
                        is_new=False,
                    )
                    raise DuplicateUploadPreventedError(msg)
                # Provably incomplete -> close old attempt failed and open fresh session
                expired = attempt.model_copy(
                    update={
                        "upload_state": UploadState.FAILED,
                        "session_uri": None,
                        "error_message": "Previous resumable upload session expired on server.",
                        "updated_at": now,
                    }
                )
                self._persist_attempt(project_dir, expired, is_new=False)
                attempt = self._create_new_attempt(
                    project_id=project_id,
                    version_tag=version_tag,
                    video_rel=video_rel,
                    publish_req=publish_req,
                    upload_meta=upload_meta,
                    channel=channel,
                    total_bytes=total_bytes,
                    approval_ids=approval_ids,
                    access_token=access_token,
                )
                self._persist_attempt(project_dir, attempt, is_new=True)
                start_offset = 0
        else:
            attempt = self._create_new_attempt(
                project_id=project_id,
                version_tag=version_tag,
                video_rel=video_rel,
                publish_req=publish_req,
                upload_meta=upload_meta,
                channel=channel,
                total_bytes=total_bytes,
                approval_ids=approval_ids,
                access_token=access_token,
            )
            self._persist_attempt(project_dir, attempt, is_new=True)
            start_offset = 0

        def _persist_progress(done: int, total: int) -> None:
            nonlocal attempt
            attempt = attempt.model_copy(update={"bytes_uploaded": done, "updated_at": utc_now()})
            self._persist_attempt(project_dir, attempt, is_new=False)
            if on_chunk_progress:
                on_chunk_progress(done, total)

        try:
            uploaded_bytes, video_payload, retries_done = self.api_client.upload_resumable_chunks(
                session_uri=str(attempt.session_uri),
                video_path=video_file,
                start_offset=start_offset,
                chunk_size=self.chunk_size,
                on_chunk_progress=_persist_progress,
                access_token=access_token,
            )
        except YouTubeUploadUncertainError as exc:
            uncertain = attempt.model_copy(
                update={
                    "upload_state": UploadState.UNCERTAIN,
                    "bytes_uploaded": exc.bytes_uploaded,
                    "error_message": str(exc),
                    "updated_at": utc_now(),
                }
            )
            self._persist_attempt(project_dir, uncertain, is_new=False)
            raise
        except YouTubeAPIError as exc:
            # Transient failures keep the session so the next run resumes instead of re-uploading.
            failed = attempt.model_copy(
                update={
                    "upload_state": UploadState.IN_PROGRESS if exc.is_retryable else UploadState.FAILED,
                    "session_uri": attempt.session_uri if exc.is_retryable else None,
                    "error_message": str(exc),
                    "updated_at": utc_now(),
                }
            )
            self._persist_attempt(project_dir, failed, is_new=False)
            raise

        attempt = attempt.model_copy(
            update={
                "bytes_uploaded": uploaded_bytes,
                "retry_count": attempt.retry_count + retries_done,
            }
        )
        return self._finalize_upload_success(
            project_dir=project_dir,
            attempt=attempt,
            video_payload=video_payload,
            access_token=access_token,
            metadata=attempt.metadata_snapshot,
        )

    def _create_new_attempt(
        self,
        *,
        project_id: str,
        version_tag: str,
        video_rel: str,
        publish_req: Any,
        upload_meta: YouTubeMetadata,
        channel: YouTubeChannelInfo,
        total_bytes: int,
        approval_ids: list[str],
        access_token: str,
    ) -> YouTubePublishRecord:
        session_uri = self.api_client.initiate_resumable_upload(
            access_token=access_token,
            metadata=upload_meta,
            total_bytes=total_bytes,
        )
        now = utc_now()
        return YouTubePublishRecord(
            attempt_id=f"yt-{uuid.uuid4().hex[:10]}",
            project_id=project_id,
            render_version=version_tag,
            video_path=video_rel,
            video_checksum=publish_req.video_checksum,
            metadata_checksum=publish_req.metadata_checksum,
            metadata_snapshot=upload_meta,
            channel_id=channel.channel_id,
            channel_title=channel.title,
            privacy_status=upload_meta.visibility,
            upload_state=UploadState.IN_PROGRESS,
            session_uri=session_uri,
            bytes_uploaded=0,
            total_bytes=total_bytes,
            verification_state=VerificationState.PENDING,
            scheduled_publish_at=upload_meta.publish_at,
            approval_ids=approval_ids,
            started_at=now,
            updated_at=now,
        )

    def _finalize_upload_success(
        self,
        *,
        project_dir: Path,
        attempt: YouTubePublishRecord,
        video_payload: dict[str, Any],
        access_token: str,
        metadata: YouTubeMetadata,
    ) -> YouTubePublishRecord:
        video_id = str(video_payload.get("id") or "").strip()
        if not video_id:
            raise YouTubeAPIError("YouTube upload completed without returning a video ID.")
        youtube_url = f"https://youtu.be/{video_id}"
        now = utc_now()

        # Record the video ID before any further call: losing it would risk a duplicate upload.
        returned_privacy = (video_payload.get("status") or {}).get("privacyStatus")
        privacy_error = (
            f"PRIVACY MISMATCH: requested '{metadata.visibility.value}' but YouTube returned "
            f"'{returned_privacy}'. Check the video in YouTube Studio now."
            if returned_privacy and returned_privacy != metadata.visibility.value
            else None
        )
        attempt = attempt.model_copy(
            update={
                "youtube_video_id": video_id,
                "youtube_url": youtube_url,
                "upload_state": UploadState.COMPLETED,
                "session_uri": None,
                "bytes_uploaded": attempt.total_bytes,
                "error_message": privacy_error,
                "completed_at": now,
                "updated_at": now,
            }
        )
        self._persist_attempt(project_dir, attempt, is_new=False)

        # YouTube only applies Shorts thumbnails once processing has succeeded.
        thumb_note = (
            f"Deferred: run 'studio youtube thumbnail {attempt.project_id}' after processing succeeds."
            if metadata.thumbnail_path
            else None
        )

        playlist_added: bool | None = None
        playlist_note: str | None = None
        if metadata.playlist_id:
            try:
                self.api_client.add_to_playlist(
                    access_token=access_token,
                    playlist_id=metadata.playlist_id,
                    video_id=video_id,
                )
                playlist_added = True
                playlist_note = f"Added to playlist '{metadata.playlist_id}'."
            except YouTubeAPIError as exc:
                playlist_added = False
                playlist_note = f"Non-fatal playlist assignment error: {exc}"

        final_attempt = attempt.model_copy(
            update={
                "thumbnail_note": thumb_note,
                "playlist_added": playlist_added,
                "playlist_note": playlist_note,
            }
        )
        self._persist_attempt(project_dir, final_attempt, is_new=False)

        # Persist publish_result.json and synchronize lifecycle
        pub_result = PublishResult(
            project_id=attempt.project_id,
            video_id=video_id,
            url=youtube_url,
            visibility=metadata.visibility,
            published_at=now,
        )
        (project_dir / "publishing" / "publish_result.json").write_text(
            pub_result.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        cfg = self._load_config(project_dir)
        cfg.publishing.uploaded = True
        self._save_config(project_dir, cfg)

        if cfg.project.status == LifecycleStage.REVIEW:
            self.lifecycle.transition(
                project_id=attempt.project_id,
                target_stage=LifecycleStage.APPROVED,
                notes="Dual SHA-256 approvals verified prior to YouTube upload.",
            )
        if self._load_config(project_dir).project.status == LifecycleStage.APPROVED:
            self.lifecycle.transition(
                project_id=attempt.project_id,
                target_stage=LifecycleStage.PUBLISHED,
                notes=f"Uploaded to YouTube ({video_id}) with privacy={metadata.visibility.value}.",
            )

        return final_attempt

    def apply_thumbnail(
        self,
        project_id: str,
        *,
        attempt_id: str | None = None,
    ) -> YouTubePublishRecord:
        """Set the approved custom thumbnail once YouTube has finished processing the video.

        An API rejection is recorded on the attempt rather than raised: the upload itself is fine.
        """
        project_dir = self._project_dir(project_id)
        attempt = self.get_latest_attempt(project_id, attempt_id=attempt_id)
        if attempt is None or not attempt.youtube_video_id:
            raise YouTubePublishingError(f"Project '{project_id}' has no uploaded YouTube video.")
        metadata = attempt.metadata_snapshot
        if not metadata.thumbnail_path:
            raise YouTubePublishingError(
                f"Project '{project_id}' was uploaded without a selected thumbnail; nothing to apply."
            )
        ledger, _ = self.approval_manager.reconcile_approvals(project_dir)
        meta_apr = ledger.latest_for_stage(ApprovalStage.METADATA)
        if (
            meta_apr is None
            or meta_apr.status != ApprovalStatus.APPROVED
            or meta_apr.artifact_checksum != attempt.metadata_checksum
        ):
            raise PublishingRejectedError("The metadata approval that selected this thumbnail is no longer valid.")
        tval = validate_thumbnail_file(
            project_dir=project_dir,
            thumbnail_rel_path=metadata.thumbnail_path,
            category_id=metadata.category_id,
        )
        if not tval.valid or not tval.mime_type:
            raise PublishingRejectedError("Invalid thumbnail: " + "; ".join(tval.errors))

        access_token, _ = self.oauth_manager.get_valid_access_token()
        remote = self.api_client.get_video(
            access_token=access_token, video_id=attempt.youtube_video_id
        )
        if (remote.get("snippet") or {}).get("channelId") != attempt.channel_id:
            raise YouTubePublishingError("Uploaded video does not belong to the approved channel.")
        processing = (remote.get("processingDetails") or {}).get("processingStatus") or "unknown"
        if processing != "succeeded":
            raise YouTubePublishingError(
                f"YouTube processing status is '{processing}'; wait for 'succeeded' before setting a thumbnail."
            )

        try:
            self.api_client.set_thumbnail(
                access_token=access_token,
                video_id=attempt.youtube_video_id,
                thumbnail_path=self._resolve_inside_project(project_dir, metadata.thumbnail_path),
                mime_type=tval.mime_type,
            )
            outcome = {
                "thumbnail_applied": True,
                "thumbnail_note": f"Applied thumbnail '{metadata.thumbnail_path}'.",
            }
        except YouTubeAPIError as exc:
            outcome = {
                "thumbnail_applied": False,
                "thumbnail_note": f"Non-fatal thumbnail rejection: {exc}",
            }
        updated = attempt.model_copy(update={**outcome, "updated_at": utc_now()})
        self._persist_attempt(project_dir, updated, is_new=False)
        return updated

    def verify(
        self,
        project_id: str,
        *,
        attempt_id: str | None = None,
    ) -> YouTubeVerificationResult:
        """Fetch uploaded video via YouTube Data API v3 and verify metadata, privacy, and state."""
        project_dir = self._project_dir(project_id)
        attempt = self.get_latest_attempt(project_id, attempt_id=attempt_id)
        if attempt is None or not attempt.youtube_video_id:
            raise YouTubePublishingError(
                f"Project '{project_id}' has no uploaded YouTube video ID to verify."
            )

        access_token, _ = self.oauth_manager.get_valid_access_token()
        remote = self.api_client.get_video(
            access_token=access_token,
            video_id=attempt.youtube_video_id,
        )

        snippet = remote.get("snippet") or {}
        status = remote.get("status") or {}
        processing = remote.get("processingDetails") or {}

        actual_title = snippet.get("title")
        actual_desc = snippet.get("description")
        actual_tags = list(snippet.get("tags") or [])
        privacy_raw = status.get("privacyStatus")
        actual_privacy = YouTubeVisibility(privacy_raw) if privacy_raw else None
        publish_at_raw = status.get("publishAt")
        actual_publish_at = (
            datetime.fromisoformat(str(publish_at_raw).replace("Z", "+00:00"))
            if publish_at_raw
            else None
        )
        proc_status = str(processing.get("processingStatus") or "unknown")
        remote_upload_status = status.get("uploadStatus")
        failure_reason = (
            status.get("failureReason")
            or status.get("rejectionReason")
            or processing.get("processingFailureReason")
        )
        actual_channel_id = snippet.get("channelId")

        mismatches: list[str] = []
        if attempt.channel_id and actual_channel_id != attempt.channel_id:
            mismatches.append(
                f"Channel mismatch: expected={attempt.channel_id}, remote={actual_channel_id or 'none'}"
            )
        if actual_title != attempt.metadata_snapshot.title:
            mismatches.append(
                f"Title mismatch: local={attempt.metadata_snapshot.title!r}, remote={actual_title!r}"
            )
        if actual_desc != attempt.metadata_snapshot.description:
            mismatches.append("Description mismatch between local snapshot and YouTube video.")
        if actual_privacy != attempt.privacy_status:
            mismatches.append(
                f"Privacy mismatch: expected={attempt.privacy_status.value}, "
                f"remote={actual_privacy.value if actual_privacy else 'none'}"
            )
        if attempt.scheduled_publish_at is not None:
            if actual_publish_at is None:
                mismatches.append("Expected scheduled publishAt timestamp is missing remotely.")
            elif abs((actual_publish_at - attempt.scheduled_publish_at).total_seconds()) > 2.0:
                mismatches.append(
                    f"Scheduled publishAt mismatch: expected={attempt.scheduled_publish_at.isoformat()}, "
                    f"remote={actual_publish_at.isoformat()}"
                )

        if mismatches:
            ver_state = VerificationState.MISMATCH
            up_state = attempt.upload_state
        elif proc_status in {"failed", "terminated"} or remote_upload_status in {
            "failed",
            "rejected",
            "deleted",
        }:
            # The bytes did arrive, so upload_state stays put; only processing failed.
            ver_state = VerificationState.FAILED
            up_state = attempt.upload_state
        elif proc_status == "processing":
            ver_state = VerificationState.PROCESSING
            up_state = attempt.upload_state
        elif proc_status != "succeeded":
            ver_state = VerificationState.PENDING  # verification incomplete
            up_state = attempt.upload_state
        else:
            ver_state = VerificationState.VERIFIED
            if actual_privacy == YouTubeVisibility.PRIVATE and actual_publish_at is not None:
                up_state = UploadState.SCHEDULED
            elif actual_privacy in {YouTubeVisibility.PUBLIC, YouTubeVisibility.UNLISTED}:
                up_state = UploadState.PUBLISHED
            else:
                up_state = UploadState.VERIFIED

        updated = attempt.model_copy(
            update={
                "verification_state": ver_state,
                "upload_state": up_state,
                "updated_at": utc_now(),
            }
        )
        self._persist_attempt(project_dir, updated, is_new=False)

        return YouTubeVerificationResult(
            attempt_id=updated.attempt_id,
            project_id=project_id,
            youtube_video_id=attempt.youtube_video_id,
            youtube_url=attempt.youtube_url or f"https://youtu.be/{attempt.youtube_video_id}",
            verified=(ver_state == VerificationState.VERIFIED),
            upload_state=up_state,
            verification_state=ver_state,
            processing_status=proc_status,
            remote_upload_status=remote_upload_status,
            failure_reason=failure_reason,
            actual_channel_id=actual_channel_id,
            actual_title=actual_title,
            actual_description=actual_desc,
            actual_privacy_status=actual_privacy,
            actual_publish_at=actual_publish_at,
            actual_tags=actual_tags,
            mismatches=mismatches,
        )

    def publish_visibility(
        self,
        project_id: str,
        *,
        visibility: YouTubeVisibility,
        attempt_id: str | None = None,
    ) -> YouTubePublishRecord:
        """Update an uploaded video's privacy status only with separate explicit approval."""
        if visibility not in {YouTubeVisibility.PUBLIC, YouTubeVisibility.UNLISTED}:
            raise PublishingRejectedError(
                "Use 'publish' only to transition to explicit 'public' or 'unlisted' visibility."
            )
        project_dir = self._project_dir(project_id)
        ledger, invalidations = self.approval_manager.reconcile_approvals(project_dir)
        if invalidations:
            raise PublishingRejectedError("Stale approvals detected: " + "; ".join(invalidations))

        attempt = self.get_latest_attempt(project_id, attempt_id=attempt_id)
        if attempt is None or not attempt.youtube_video_id:
            raise YouTubePublishingError(
                f"Project '{project_id}' must be uploaded privately before changing visibility."
            )

        required_stage = (
            ApprovalStage.PUBLIC_RELEASE
            if visibility == YouTubeVisibility.PUBLIC
            else ApprovalStage.UNLISTED_RELEASE
        )
        rel_apr = ledger.latest_for_stage(required_stage)
        vid_apr = ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO)
        meta_apr = ledger.latest_for_stage(ApprovalStage.METADATA)
        if (
            rel_apr is None
            or rel_apr.status != ApprovalStatus.APPROVED
            or vid_apr is None
            or vid_apr.status != ApprovalStatus.APPROVED
            or meta_apr is None
            or meta_apr.status != ApprovalStatus.APPROVED
        ):
            raise PublishingRejectedError(
                f"Explicit human approval '{required_stage.value}' is missing or invalidated."
            )

        # Verify current render & metadata checksums still match what was uploaded and approved
        video_file = self._resolve_inside_project(project_dir, attempt.video_path)
        meta_file = project_dir / PUBLISHING_METADATA_FILENAME
        if compute_sha256(video_file) != attempt.video_checksum or compute_sha256(meta_file) != attempt.metadata_checksum:
            raise PublishingRejectedError(
                "Local video or metadata changed since upload; re-approve and re-upload before publishing."
            )
        if rel_apr.artifact_checksum != attempt.video_checksum:
            raise PublishingRejectedError(
                f"Approval '{required_stage.value}' is stale relative to uploaded video checksum."
            )
        if rel_apr.target_video_id and rel_apr.target_video_id != attempt.youtube_video_id:
            raise PublishingRejectedError(
                f"Approval '{required_stage.value}' targets video '{rel_apr.target_video_id}', not '{attempt.youtube_video_id}'."
            )

        access_token, _ = self.oauth_manager.get_valid_access_token()
        self.api_client.update_video_status(
            access_token=access_token,
            video_id=attempt.youtube_video_id,
            status_payload={
                "privacyStatus": visibility.value,
                "selfDeclaredMadeForKids": attempt.metadata_snapshot.made_for_kids,
            },
        )
        now = utc_now()
        approval_ids = list(dict.fromkeys([*attempt.approval_ids, rel_apr.approval_id]))
        updated = attempt.model_copy(
            update={
                "privacy_status": visibility,
                "upload_state": UploadState.PUBLISHED,
                "scheduled_publish_at": None,
                "approval_ids": approval_ids,
                "updated_at": now,
            }
        )
        self._persist_attempt(project_dir, updated, is_new=False)

        # Keep publish_result.json synchronized cleanly
        pub_result = PublishResult(
            project_id=project_id,
            video_id=attempt.youtube_video_id,
            url=attempt.youtube_url or f"https://youtu.be/{attempt.youtube_video_id}",
            visibility=visibility,
            published_at=now,
        )
        (project_dir / "publishing" / "publish_result.json").write_text(
            pub_result.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        self.verify(project_id, attempt_id=updated.attempt_id)
        refreshed = self.get_latest_attempt(project_id, attempt_id=updated.attempt_id)
        assert refreshed is not None
        return refreshed

    def schedule_publication(
        self,
        project_id: str,
        *,
        publish_at: datetime,
        attempt_id: str | None = None,
    ) -> YouTubePublishRecord:
        """Schedule a previously uploaded private video with separate explicit approval."""
        if publish_at.tzinfo is None:
            raise PublishingRejectedError(
                "Scheduled publish timestamp must include an explicit timezone."
            )
        utc_ts = publish_at.astimezone(timezone.utc)
        if utc_ts <= utc_now() + timedelta(seconds=60):
            raise PublishingRejectedError(
                "Scheduled publish timestamp must be at least 60 seconds in the future."
            )

        project_dir = self._project_dir(project_id)
        ledger, invalidations = self.approval_manager.reconcile_approvals(project_dir)
        if invalidations:
            raise PublishingRejectedError("Stale approvals detected: " + "; ".join(invalidations))

        attempt = self.get_latest_attempt(project_id, attempt_id=attempt_id)
        if attempt is None or not attempt.youtube_video_id:
            raise YouTubePublishingError(
                f"Project '{project_id}' must be uploaded privately before scheduling publication."
            )
        if attempt.privacy_status != YouTubeVisibility.PRIVATE:
            raise PublishingRejectedError(
                "YouTube Data API requires privacyStatus='private' to schedule publication."
            )

        sched_apr = ledger.latest_for_stage(ApprovalStage.SCHEDULED_PUBLICATION)
        if sched_apr is None or sched_apr.status != ApprovalStatus.APPROVED:
            raise PublishingRejectedError(
                "Explicit 'scheduled_publication' human approval is missing or invalidated."
            )
        if sched_apr.artifact_checksum != attempt.video_checksum:
            raise PublishingRejectedError(
                "Scheduled publication approval does not match uploaded video checksum."
            )
        if (
            sched_apr.scheduled_publish_at is None
            or abs((sched_apr.scheduled_publish_at - utc_ts).total_seconds()) > 1.0
        ):
            raise PublishingRejectedError(
                "Requested publish_at timestamp does not match the approved scheduled_publish_at."
            )

        video_file = self._resolve_inside_project(project_dir, attempt.video_path)
        meta_file = project_dir / PUBLISHING_METADATA_FILENAME
        if compute_sha256(video_file) != attempt.video_checksum or compute_sha256(meta_file) != attempt.metadata_checksum:
            raise PublishingRejectedError(
                "Local video or metadata changed since upload; re-approve before scheduling."
            )

        access_token, _ = self.oauth_manager.get_valid_access_token()
        try:
            self.api_client.update_video_status(
                access_token=access_token,
                video_id=attempt.youtube_video_id,
                status_payload={
                    "privacyStatus": "private",
                    "publishAt": utc_ts.isoformat().replace("+00:00", "Z"),
                    "selfDeclaredMadeForKids": attempt.metadata_snapshot.made_for_kids,
                },
            )
        except YouTubeAPIError as exc:
            # Record scheduling failure cleanly without mutating privacy_status
            failed_sched = attempt.model_copy(
                update={
                    "error_message": f"Scheduling failed: {exc}",
                    "updated_at": utc_now(),
                }
            )
            self._persist_attempt(project_dir, failed_sched, is_new=False)
            raise

        approval_ids = list(dict.fromkeys([*attempt.approval_ids, sched_apr.approval_id]))
        updated = attempt.model_copy(
            update={
                "privacy_status": YouTubeVisibility.PRIVATE,
                "upload_state": UploadState.SCHEDULED,
                "scheduled_publish_at": utc_ts,
                "approval_ids": approval_ids,
                "error_message": None,
                "updated_at": utc_now(),
            }
        )
        self._persist_attempt(project_dir, updated, is_new=False)
        self.verify(project_id, attempt_id=updated.attempt_id)
        refreshed = self.get_latest_attempt(project_id, attempt_id=updated.attempt_id)
        assert refreshed is not None
        return refreshed
