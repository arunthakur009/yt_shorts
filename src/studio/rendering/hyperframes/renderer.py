"""HyperFrames Renderer implementation and runtime detection."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from studio.publishing.approvals import compute_sha256
from studio.rendering.assets import AssetResolver
from studio.rendering.base import RenderRequest, RenderResult
from studio.rendering.engine import RenderError
from studio.rendering.hyperframes.project_builder import HyperFramesProjectBuilder
from studio.rendering.timeline import TimelineCalculator
from studio.schemas import utc_now

NODE_RUNTIME_DIR = Path(__file__).resolve().parent.parent / "node"
LOCAL_HYPERFRAMES_BIN = NODE_RUNTIME_DIR / "node_modules" / ".bin" / "hyperframes"
LOCAL_HYPERFRAMES_PKG = (
    NODE_RUNTIME_DIR / "node_modules" / "hyperframes" / "package.json"
)


class HyperFramesError(RenderError):
    """Raised when HyperFrames is unavailable, lint fails, or rendering fails."""


@dataclass(frozen=True)
class HyperFramesRuntimeInfo:
    """Detected HyperFrames CLI, Node.js, and Chromium runtime status."""

    available: bool
    executable: Path | None
    version: str | None
    node_bin: str | None
    chromium_path: Path | None
    error: str | None = None


def find_chromium_executable() -> Path | None:
    """Locate an existing local Chromium / headless-shell binary without downloading one."""
    for env_var in (
        "HYPERFRAMES_BROWSER_PATH",
        "STUDIO_CHROMIUM_PATH",
        "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH",
    ):
        val = os.environ.get(env_var)
        if val:
            candidate = Path(val).expanduser()
            if candidate.is_file():
                return candidate

    pw_cache = Path.home() / ".cache" / "ms-playwright"
    if pw_cache.is_dir():
        for entry in sorted(pw_cache.iterdir()):
            if entry.name.startswith("chromium_headless_shell-"):
                candidate = entry / "chrome-linux" / "headless_shell"
                if candidate.is_file():
                    return candidate
            if entry.name.startswith("chromium-"):
                candidate = entry / "chrome-linux" / "chrome"
                if candidate.is_file():
                    return candidate

    for sys_path in (
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        candidate = Path(sys_path)
        if candidate.is_file():
            return candidate
    return None


def detect_hyperframes_runtime(
    *,
    hyperframes_bin: str | Path | None = None,
    node_bin: str | None = None,
) -> HyperFramesRuntimeInfo:
    """Inspect Node.js, pinned local HyperFrames CLI, and cached Chromium availability."""
    resolved_node = node_bin or shutil.which("node")
    if not resolved_node:
        return HyperFramesRuntimeInfo(
            available=False,
            executable=None,
            version=None,
            node_bin=None,
            chromium_path=find_chromium_executable(),
            error="Node.js (>=22.19) not found on PATH. Install Node.js first.",
        )

    candidate_bin: Path | None = None
    if hyperframes_bin is not None:
        candidate_bin = Path(hyperframes_bin).expanduser()
    elif os.environ.get("STUDIO_HYPERFRAMES_BIN"):
        candidate_bin = Path(os.environ["STUDIO_HYPERFRAMES_BIN"]).expanduser()
    elif LOCAL_HYPERFRAMES_BIN.is_file():
        candidate_bin = LOCAL_HYPERFRAMES_BIN
    else:
        on_path = shutil.which("hyperframes")
        if on_path:
            candidate_bin = Path(on_path)

    if candidate_bin is None or not candidate_bin.is_file():
        return HyperFramesRuntimeInfo(
            available=False,
            executable=candidate_bin,
            version=None,
            node_bin=resolved_node,
            chromium_path=find_chromium_executable(),
            error=(
                "HyperFrames CLI not installed. Run "
                "'PUPPETEER_SKIP_DOWNLOAD=1 npm install --prefix src/studio/rendering/node'."
            ),
        )

    version: str | None = None
    if LOCAL_HYPERFRAMES_PKG.is_file():
        try:
            version = json.loads(LOCAL_HYPERFRAMES_PKG.read_text(encoding="utf-8")).get(
                "version"
            )
        except Exception:
            version = None

    if version is None:
        proc = subprocess.run(
            [str(candidate_bin), "--version"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            version = proc.stdout.strip().splitlines()[0]

    return HyperFramesRuntimeInfo(
        available=True,
        executable=candidate_bin,
        version=version,
        node_bin=resolved_node,
        chromium_path=find_chromium_executable(),
    )


class HyperFramesRenderer:
    """HyperFrames implementation of the Stage 1 Renderer protocol."""

    def __init__(
        self,
        *,
        hyperframes_bin: str | Path | None = None,
        node_bin: str | None = None,
        project_builder: HyperFramesProjectBuilder | None = None,
    ) -> None:
        self.hyperframes_bin = hyperframes_bin
        self.node_bin = node_bin
        self.project_builder = project_builder or HyperFramesProjectBuilder()

    @property
    def name(self) -> str:
        return "hyperframes"

    @staticmethod
    def _build_env(chromium_path: Path | None) -> dict[str, str]:
        env = dict(os.environ)
        if chromium_path is not None:
            env.setdefault("HYPERFRAMES_BROWSER_PATH", str(chromium_path))
        env.setdefault("PUPPETEER_SKIP_DOWNLOAD", "1")
        return env

    def render(self, request: RenderRequest) -> RenderResult:
        """Build an isolated HyperFrames workspace, lint it, and render MP4."""
        if request.output_path.exists() and not request.overwrite:
            raise HyperFramesError(
                f"Output file already exists: {request.output_path}. "
                "Use --overwrite or specify a new --output-version."
            )

        runtime = detect_hyperframes_runtime(
            hyperframes_bin=self.hyperframes_bin,
            node_bin=self.node_bin,
        )
        if not runtime.available or runtime.executable is None:
            raise HyperFramesError(runtime.error or "HyperFrames CLI is unavailable.")

        timeline = TimelineCalculator.build(
            request.storyboard,
            request.video_config,
            preview=request.preview,
            resolution=request.resolution,
            fps_override=request.fps,
        )
        resolved_assets = AssetResolver.resolve_storyboard_assets(
            project_dir=request.project_dir,
            storyboard=request.storyboard,
        )

        mode_tag = "preview" if request.preview else "final"
        version_tag = request.output_version or "v1"
        scene_suffix = f"_scene_{request.scene_id}" if request.scene_id else ""
        workspace_dir = request.work_dir or (
            request.project_dir
            / "production"
            / "hyperframes"
            / f"{mode_tag}_{version_tag}{scene_suffix}"
        )

        workspace = self.project_builder.build(
            workspace_dir=workspace_dir,
            storyboard=request.storyboard,
            timeline=timeline,
            resolved_assets=resolved_assets,
            scene_id=request.scene_id,
            hyperframes_version=runtime.version or "unknown",
        )

        env = self._build_env(runtime.chromium_path)

        # 1. Lint generated HyperFrames composition
        lint_proc = subprocess.run(
            [str(runtime.executable), "lint", str(workspace.workspace_dir), "--json"],
            shell=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        if lint_proc.returncode != 0:
            raise HyperFramesError(
                f"HyperFrames lint failed (exit={lint_proc.returncode}):\n"
                f"{lint_proc.stdout.strip() or lint_proc.stderr.strip()}"
            )
        try:
            lint_payload = json.loads(lint_proc.stdout)
            if lint_payload.get("errorCount", 0) > 0:
                raise HyperFramesError(
                    f"HyperFrames lint reported {lint_payload['errorCount']} error(s): "
                    f"{json.dumps(lint_payload.get('findings', []))}"
                )
        except json.JSONDecodeError:
            # Non-JSON output with zero exit code is allowed if stdout is clean
            pass

        # 2. Render to a temp MP4 so existing final output is never corrupted on failure
        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_output = request.output_path.with_suffix(".tmp.mp4")
        if temp_output.exists():
            temp_output.unlink()

        quality_preset = "draft" if request.preview else "standard"
        render_cmd = [
            str(runtime.executable),
            "render",
            str(workspace.workspace_dir),
            "--output",
            str(temp_output.resolve()),
            "--fps",
            str(workspace.fps),
            "--quality",
            quality_preset,
            "--workers",
            "1",
            "--low-memory-mode",
            "--no-browser-gpu",
        ]

        try:
            render_proc = subprocess.run(
                render_cmd,
                shell=False,
                capture_output=True,
                text=True,
                env=env,
                cwd=str(workspace.workspace_dir),
                timeout=600,
                check=False,
            )
            if render_proc.returncode != 0:
                raise HyperFramesError(
                    f"HyperFrames render failed (exit={render_proc.returncode}):\n"
                    f"{render_proc.stderr.strip() or render_proc.stdout.strip()}"
                )
            if not temp_output.is_file() or temp_output.stat().st_size == 0:
                raise HyperFramesError(
                    f"HyperFrames render exited cleanly but produced no video at {temp_output}."
                )
            temp_output.replace(request.output_path)
        finally:
            if temp_output.exists():
                temp_output.unlink()

        checksum = compute_sha256(request.output_path)
        expected_frames = round(workspace.total_duration_seconds * workspace.fps)

        metadata_path = workspace.workspace_dir / "hyperframes_render_metadata.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "renderer": self.name,
                    "hyperframes_version": runtime.version,
                    "rendered_at": utc_now().isoformat(),
                    "command": render_cmd,
                    "chromium_path": str(runtime.chromium_path) if runtime.chromium_path else None,
                    "output_path": str(request.output_path),
                    "output_checksum": checksum,
                    "width": workspace.width,
                    "height": workspace.height,
                    "fps": workspace.fps,
                    "duration_seconds": workspace.total_duration_seconds,
                    "quality_preset": quality_preset,
                    "preview": request.preview,
                    "scene_id": request.scene_id,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        return RenderResult(
            output_path=request.output_path,
            duration_seconds=workspace.total_duration_seconds,
            width=workspace.width,
            height=workspace.height,
            fps=workspace.fps,
            renderer_name=self.name,
            output_checksum=checksum,
            frame_count=expected_frames,
            preview=request.preview,
            scene_outputs={},
        )
