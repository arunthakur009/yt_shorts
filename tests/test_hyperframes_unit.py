"""Unit and failure-mode tests for HyperFrames selection, isolation, and error handling."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from studio.project import ProjectEngine, ProjectEngineError
from studio.rendering import (
    CodeDrivenRenderer,
    HyperFramesError,
    HyperFramesRenderer,
    Renderer,
    RenderError,
    RenderRequest,
    resolve_renderer,
)
from studio.schemas import (
    LifecycleStage,
    SceneSpec,
    SceneType,
    Storyboard,
    VideoConfig,
)


def _prepare_storyboard_project(
    engine: ProjectEngine,
    *,
    renderer: str | None = None,
    with_missing_asset: bool = False,
) -> tuple[str, Path, Storyboard]:
    rec, _, _ = engine.create_project(
        "HyperFrames unit test project",
        renderer=renderer,
    )
    pdir = rec.project_dir
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)
    (pdir / "research" / "notes.md").write_text("notes\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)
    (pdir / "script" / "script.md").write_text("script\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)

    scenes = [
        SceneSpec(
            scene_id="intro",
            order=1,
            scene_type=SceneType.TITLE_CARD,
            title="Intro Title",
            start_time=0.0,
            duration=1.5,
        ),
    ]
    if with_missing_asset:
        scenes.append(
            SceneSpec(
                scene_id="pic",
                order=2,
                scene_type=SceneType.IMAGE_SCENE,
                title="Missing Photo",
                start_time=1.5,
                duration=1.5,
                asset_refs=["assets/missing.png"],
            )
        )
    else:
        scenes.append(
            SceneSpec(
                scene_id="body",
                order=2,
                scene_type=SceneType.TEXT_SCENE,
                title="Body",
                start_time=1.5,
                duration=1.5,
                visual_spec={"body": "Animated typography test", "highlights": ["typography"]},
            )
        )

    sb = Storyboard(project_id=rec.id, fps=24, total_duration=3.0, scenes=scenes)
    (pdir / "storyboard" / "storyboard.json").write_text(
        sb.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return rec.id, pdir, sb


def test_renderer_selection_and_protocol_conformance() -> None:
    assert isinstance(HyperFramesRenderer(), Renderer)
    assert isinstance(resolve_renderer("code_driven"), CodeDrivenRenderer)
    assert isinstance(resolve_renderer("hyperframes"), HyperFramesRenderer)
    assert resolve_renderer(None).name == "code_driven"

    with pytest.raises(RenderError, match="Unsupported renderer"):
        resolve_renderer("nonexistent_backend")


def test_project_config_renderer_hyperframes_selected_automatically(
    engine: ProjectEngine,
) -> None:
    pid, pdir, _ = _prepare_storyboard_project(engine, renderer="hyperframes")
    # Verify missing hyperframes executable surfaces clear error and records failure
    with patch(
        "studio.rendering.hyperframes.renderer.detect_hyperframes_runtime"
    ) as mock_detect:
        from studio.rendering.hyperframes import HyperFramesRuntimeInfo

        mock_detect.return_value = HyperFramesRuntimeInfo(
            available=False,
            executable=None,
            version=None,
            node_bin="/usr/bin/node",
            chromium_path=None,
            error="HyperFrames CLI not installed. Run npm install...",
        )
        with pytest.raises(ProjectEngineError, match="HyperFrames CLI not installed"):
            engine.render_project(pid)

    assert engine.status_project(pid).current_stage == LifecycleStage.FAILED
    assert engine.status_project(pid).failed_stage == LifecycleStage.RENDERING
    resumed = engine.lifecycle.resume_project(project_id=pid)
    assert resumed.lifecycle_status == LifecycleStage.RENDERING


def test_hyperframes_missing_assets_and_overwrite_and_failed_subprocess(
    engine: ProjectEngine,
) -> None:
    # 1. Missing asset rejected before invoking HyperFrames
    pid_missing, _, _ = _prepare_storyboard_project(engine, with_missing_asset=True)
    with pytest.raises(ProjectEngineError, match="missing asset"):
        engine.render_project(pid_missing, renderer_name="hyperframes", preview=True)

    # 2. Failed subprocess preserves existing output and raises HyperFramesError
    pid, pdir, sb = _prepare_storyboard_project(engine)
    existing_out = pdir / "renders" / "final_v1.mp4"
    existing_out.parent.mkdir(parents=True, exist_ok=True)
    existing_out.write_bytes(b"good-previous-render")

    renderer = HyperFramesRenderer()
    # Without overwrite -> refused
    with pytest.raises(HyperFramesError, match="already exists"):
        renderer.render(
            RenderRequest(
                project_id=pid,
                project_dir=pdir,
                storyboard=sb,
                video_config=VideoConfig(),
                output_path=existing_out,
                overwrite=False,
            )
        )

    # With overwrite + failing render subprocess -> existing file NOT corrupted
    lint_ok = subprocess.CompletedProcess(
        args=["hyperframes", "lint"],
        returncode=0,
        stdout='{"ok": true, "errorCount": 0}',
        stderr="",
    )
    render_fail = subprocess.CompletedProcess(
        args=["hyperframes", "render"],
        returncode=1,
        stdout="",
        stderr="Simulated Chrome crash during capture",
    )
    with patch(
        "studio.rendering.hyperframes.renderer.subprocess.run",
        side_effect=[lint_ok, render_fail],
    ):
        with pytest.raises(HyperFramesError, match="Simulated Chrome crash"):
            renderer.render(
                RenderRequest(
                    project_id=pid,
                    project_dir=pdir,
                    storyboard=sb,
                    video_config=VideoConfig(),
                    output_path=existing_out,
                    overwrite=True,
                )
            )
    assert existing_out.read_bytes() == b"good-previous-render"


def test_hyperframes_workspace_builder_with_three_and_procedural_passes_lint(
    tmp_path: Path,
) -> None:
    from studio.rendering.hyperframes import (
        HyperFramesProjectBuilder,
        detect_hyperframes_runtime,
        find_chromium_executable,
    )
    from studio.rendering.timeline import TimelineCalculator

    sb = Storyboard(
        project_id="hf-lint-01",
        fps=24,
        total_duration=3.0,
        scenes=[
            SceneSpec(
                scene_id="proc1",
                order=1,
                scene_type=SceneType.PROCEDURAL_SCENE,
                title="Procedural",
                start_time=0.0,
                duration=1.5,
            ),
            SceneSpec(
                scene_id="three1",
                order=2,
                scene_type=SceneType.THREE_SCENE,
                title="ThreeJS",
                start_time=1.5,
                duration=1.5,
                visual_spec={"variant": "monolith"},
            ),
        ],
    )
    timeline = TimelineCalculator.build(sb, VideoConfig(), preview=True)
    work_dir = tmp_path / "hf_ws"
    ws = HyperFramesProjectBuilder().build(
        workspace_dir=work_dir,
        storyboard=sb,
        timeline=timeline,
        resolved_assets={},
        hyperframes_version="0.10.63",
    )
    assert (ws.workspace_dir / "lib" / "three.module.js").is_file()
    assert (ws.workspace_dir / "lib" / "gsap.min.js").is_file()

    runtime = detect_hyperframes_runtime()
    if runtime.available and runtime.executable is not None:
        import json
        import os

        env = dict(os.environ)
        browser = find_chromium_executable()
        if browser:
            env["HYPERFRAMES_BROWSER_PATH"] = str(browser)
        lint = subprocess.run(
            [str(runtime.executable), "lint", str(ws.workspace_dir), "--json"],
            shell=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        assert lint.returncode == 0, lint.stdout + lint.stderr
        payload = json.loads(lint.stdout)
        assert payload["errorCount"] == 0
