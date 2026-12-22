"""Unit and integration tests for FFmpeg handling, lifecycle, QA, and approvals."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from studio.config import PUBLISHING_METADATA_FILENAME
from studio.project import ProjectEngine, ProjectEngineError
from studio.publishing import ApprovalManager, PublishingPolicy, PublishingRejectedError
from studio.quality import QualityAuditRequest, VideoQualityAuditor
from studio.rendering import (
    CodeDrivenRenderer,
    FFmpegComposer,
    FFmpegError,
    Renderer,
    RenderError,
    RenderRequest,
    RenderResult,
)
from studio.schemas import (
    ApprovalStage,
    ApprovalStatus,
    LifecycleStage,
    SceneSpec,
    SceneType,
    Storyboard,
    YouTubeMetadata,
    YouTubeVisibility,
    utc_now,
)


class _DummyRenderer:
    """Deterministic lightweight renderer for lifecycle & approval unit tests."""

    def __init__(self, *, fail: bool = False, payload: bytes = b"mp4-v1") -> None:
        self.fail = fail
        self.payload = payload

    @property
    def name(self) -> str:
        return "dummy_code_driven"

    def render(self, request: RenderRequest) -> RenderResult:
        if self.fail:
            raise RenderError("Simulated renderer crash")
        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_bytes(self.payload)
        return RenderResult(
            output_path=request.output_path,
            duration_seconds=request.storyboard.total_duration,
            width=360,
            height=640,
            fps=24,
            renderer_name=self.name,
            output_checksum="a" * 64,
            frame_count=int(request.storyboard.total_duration * 24),
            preview=request.preview,
            scene_outputs={s.scene_id: request.output_path for s in request.storyboard.scenes},
        )


class _DummyAuditor:
    def __init__(self, *, passed: bool = True) -> None:
        self.passed = passed

    def audit(self, request: QualityAuditRequest):
        from studio.publishing.approvals import compute_sha256
        from studio.schemas import QualityCheckItem, QualityReport

        return QualityReport(
            project_id=request.project_id,
            video_path=str(request.video_path.relative_to(request.project_dir)),
            video_checksum=compute_sha256(request.video_path),
            checked_at=utc_now(),
            passed=self.passed,
            checks=[QualityCheckItem(name="mock_check", passed=self.passed, details="mock")],
            summary="Passed" if self.passed else "Simulated QA failure",
        )


def _advance_to_storyboard(engine: ProjectEngine) -> tuple[str, Path, Storyboard]:
    rec, _, _ = engine.create_project("Test rendering lifecycle project")
    pdir = rec.project_dir
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)
    (pdir / "research" / "notes.md").write_text("Research notes\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)
    (pdir / "script" / "script.md").write_text("Script text\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)

    sb = Storyboard(
        project_id=rec.id,
        fps=24,
        total_duration=3.0,
        scenes=[
            SceneSpec(
                scene_id="s1",
                order=1,
                scene_type=SceneType.TITLE_CARD,
                title="Title",
                start_time=0.0,
                duration=1.5,
            ),
            SceneSpec(
                scene_id="s2",
                order=2,
                scene_type=SceneType.TEXT_SCENE,
                title="Text",
                start_time=1.5,
                duration=1.5,
            ),
        ],
    )
    (pdir / "storyboard" / "storyboard.json").write_text(
        sb.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return rec.id, pdir, sb


def test_code_driven_renderer_satisfies_protocol() -> None:
    assert isinstance(CodeDrivenRenderer(), Renderer)


def test_ffmpeg_error_handling_on_nonzero_exit(tmp_path: Path) -> None:
    composer = FFmpegComposer(ffmpeg_bin="/usr/bin/ffmpeg")
    clip = tmp_path / "c1.mp4"
    clip.write_bytes(b"data")
    fake_proc = subprocess.CompletedProcess(
        args=["ffmpeg"], returncode=1, stdout="", stderr="Invalid codec option"
    )
    with patch("studio.rendering.ffmpeg.subprocess.run", return_value=fake_proc):
        with pytest.raises(FFmpegError, match="Invalid codec option"):
            composer.compose_clips(
                planned_scenes=(
                    # single dummy planned scene not iterated when len == 1
                    None,  # type: ignore[arg-type]
                ),
                scene_clips=[clip],
                output_path=tmp_path / "out.mp4",
                fps=30,
            )


def test_render_lifecycle_failure_recovery_and_approval_invalidation(
    engine: ProjectEngine,
) -> None:
    pid, pdir, _ = _advance_to_storyboard(engine)

    # 1. Render failure records failure event and allows resume
    with pytest.raises(ProjectEngineError, match="Simulated renderer crash"):
        engine.render_project(
            pid,
            renderer=_DummyRenderer(fail=True),
            auditor=_DummyAuditor(passed=True),
        )
    assert engine.status_project(pid).current_stage == LifecycleStage.FAILED
    assert engine.status_project(pid).failed_stage == LifecycleStage.RENDERING

    resumed = engine.lifecycle.resume_project(project_id=pid)
    assert resumed.lifecycle_status == LifecycleStage.RENDERING

    # 2. Retry succeeds -> advances to review (never approved/published), registers artifact
    outcome = engine.render_project(
        pid,
        renderer=_DummyRenderer(fail=False, payload=b"mp4-v1"),
        auditor=_DummyAuditor(passed=True),
    )
    assert outcome.lifecycle_status == LifecycleStage.REVIEW
    assert (pdir / "renders" / "final_v1.mp4").is_file()

    # Cannot overwrite final_v1.mp4 without --overwrite
    with pytest.raises(ProjectEngineError, match="already exists"):
        engine.render_project(
            pid,
            renderer=_DummyRenderer(fail=False, payload=b"mp4-v1b"),
            auditor=_DummyAuditor(passed=True),
        )

    # 3. Approve video & metadata, then replace artifact with v2 -> prior approval invalidated!
    meta_path = pdir / PUBLISHING_METADATA_FILENAME
    meta_path.write_text(
        YouTubeMetadata(
            title="Test",
            description="Desc",
            visibility=YouTubeVisibility.PRIVATE,
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    approvals = ApprovalManager()
    approvals.approve_artifact(
        project_dir=pdir,
        stage=ApprovalStage.FINAL_VIDEO,
        artifact_rel_path="renders/final_v1.mp4",
    )
    approvals.approve_artifact(
        project_dir=pdir,
        stage=ApprovalStage.METADATA,
        artifact_rel_path=PUBLISHING_METADATA_FILENAME,
    )

    outcome_v2 = engine.render_project(
        pid,
        output_version="v2",
        renderer=_DummyRenderer(fail=False, payload=b"mp4-v2"),
        auditor=_DummyAuditor(passed=True),
    )
    assert len(outcome_v2.invalidated_approvals) == 1
    ledger = approvals.load_ledger(pdir, pid)
    assert ledger.latest_for_stage(ApprovalStage.FINAL_VIDEO).status == ApprovalStatus.INVALIDATED

    with pytest.raises(PublishingRejectedError, match="final_video"):
        PublishingPolicy().validate_ready_to_publish(project_dir=pdir)


def test_qa_auditor_rejects_missing_file(tmp_path: Path, engine: ProjectEngine) -> None:
    rec, config, _ = engine.create_project("QA missing video check")
    auditor = VideoQualityAuditor()
    report = auditor.audit(
        QualityAuditRequest(
            project_id=rec.id,
            project_dir=rec.project_dir,
            video_path=rec.project_dir / "renders" / "does_not_exist.mp4",
            config=config,
        )
    )
    assert not report.passed
    assert report.checks[0].name == "file_exists_non_empty"
    assert not report.checks[0].passed
