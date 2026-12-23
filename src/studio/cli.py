"""Typer CLI for Beyond the Unknown Studio."""

from __future__ import annotations

import importlib.metadata
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
import yaml
from rich import box
from rich.console import Console
from rich.table import Table

from studio import __version__
from studio.audio import (
    TTSProviderError,
    TTSProviderType,
    resolve_tts_provider,
    setup_kokoro_models,
)
from studio.config import PRODUCT_NAME, StudioPaths
from studio.intelligence import (
    ARTIFACT_ORDER,
    ArtifactName,
    MissingCreativeMetadataError,
    MissingDraftsError,
    RegenerationError,
    StaleDependencyConflictError,
    ValidationFailureError,
)
from studio.project import ProjectEngine, ProjectEngineError
from studio.publishing import PublishingRejectedError
from studio.quality import VideoProbeError, probe_video
from studio.references import ReferenceInspectionError, ReferenceNotFoundError
from studio.registry import ProjectNotFoundError, ProjectRegistry
from studio.rendering import detect_hyperframes_runtime
from studio.schemas import LifecycleStage, VisualStyle, YouTubeVisibility
from studio.youtube import (
    DuplicateUploadPreventedError,
    YouTubeAPIError,
    YouTubeOAuthError,
    YouTubeOAuthManager,
    YouTubePrepareSummary,
    YouTubePublishingError,
    YouTubePublishingService,
    YouTubeUploadUncertainError,
)

app = typer.Typer(
    name="studio",
    no_args_is_help=True,
    help=(
        f"{PRODUCT_NAME} — a local, AI-assisted studio for cinematic, research-driven "
        "historical videos and YouTube Shorts.\n\n"
        "Typical workflow:\n"
        '  studio create "The mystery of the Mary Celeste"\n'
        "  studio creative commit <project-id> --brief-file brief.json ...\n"
        "  studio inspect-creative <project-id>\n"
        "  studio audio generate <project-id>\n"
        "  studio audio mix <project-id>\n"
        "  studio render <project-id> --with-audio\n"
        "  studio inspect-render <project-id>\n\n"
        "Finished videos are saved under projects/<project-id>/renders/."
    ),
)

audio_app = typer.Typer(
    name="audio",
    no_args_is_help=True,
    help=(
        "Generate narration and captions, mix music and sound effects, and check audio quality.\n\n"
        "Examples:\n"
        "  studio audio doctor\n"
        "  studio audio voices --provider edge_tts\n"
        "  studio audio generate <project-id> --script-file narration.json\n"
        "  studio audio mix <project-id>\n"
        "  studio audio inspect <project-id>"
    ),
)
app.add_typer(audio_app, name="audio", rich_help_panel="Production")

creative_app = typer.Typer(
    name="creative",
    no_args_is_help=True,
    help=(
        "Develop a project's research, script, storyboard, and production plan (no LLM API key required).\n\n"
        "Examples:\n"
        '  studio creative research <project-id> --query "fast radio bursts" --json\n'
        "  studio creative budget <project-id> --duration 30 --json\n"
        "  studio creative commit <project-id> --brief-file brief.json --script-file script.json --storyboard-file sb.json --json\n"
        "  studio creative plan <project-id> --json\n"
        "  studio creative contract <project-id> script --json\n"
        "  studio creative regenerate <project-id> --draft script=script.json --auto-plan --json"
    ),
)
app.add_typer(creative_app, name="creative", rich_help_panel="Creative development")

reference_app = typer.Typer(
    name="reference",
    no_args_is_help=True,
    help=(
        "Analyze reference videos and apply their pacing and style to a project.\n\n"
        "Examples:\n"
        "  studio reference add ./clip.mp4 --title 'Deep Ocean Ref' --json\n"
        "  studio reference list --json\n"
        "  studio reference inspect <reference-id> --json\n"
        "  studio reference analyze <reference-id> --max-frames 6 --json\n"
        "  studio reference report <reference-id> --json\n"
        "  studio reference attach <project-id> <reference-id> --json\n"
        "  studio reference profile <project-id> --json"
    ),
)
app.add_typer(reference_app, name="reference", rich_help_panel="Creative development")

youtube_app = typer.Typer(
    name="youtube",
    no_args_is_help=True,
    help=(
        "Optional: upload a finished video to YouTube from the command line.\n\n"
        "Not needed to produce or export videos; you can upload files from renders/ yourself.\n\n"
        "Examples:\n"
        "  studio youtube connect\n"
        "  studio youtube status --json\n"
        "  studio youtube prepare <project-id> --json\n"
        "  studio youtube approve <project-id> --yes\n"
        "  studio youtube upload <project-id> --privacy private --yes\n"
        "  studio youtube verify <project-id> --json\n"
        "  studio youtube history <project-id> --json\n"
        "  studio youtube publish <project-id> --privacy public --yes\n"
        "  studio youtube schedule <project-id> --at 2027-01-15T18:00:00Z --yes"
    ),
)
app.add_typer(youtube_app, name="youtube", rich_help_panel="Optional integrations")

console = Console()
err_console = Console(stderr=True)


def _emit_json(payload: object) -> None:
    """Print deterministic, ANSI-free JSON for coding-agent & script consumers."""
    typer.echo(json.dumps(payload, indent=2, default=str))


def _build_engine(base_dir: Path | None = None) -> ProjectEngine:
    paths = StudioPaths.resolve(base_dir=base_dir)
    return ProjectEngine(paths=paths)


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"{PRODUCT_NAME} v{__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show studio version and exit.",
    ),
) -> None:
    """Beyond the Unknown Studio CLI."""


@app.command(
    "create",
    rich_help_panel="Projects",
    help=(
        "Create a new video project from a prompt or prompt file.\n\n"
        "Examples:\n"
        '  studio create "Create a cinematic Short about the Mary Celeste mystery"\n'
        "  studio create --prompt-file idea.md --template documentary"
    ),
)
def create_command(
    prompt: Optional[str] = typer.Argument(
        None,
        help="Natural-language video prompt.",
    ),
    prompt_file: Optional[Path] = typer.Option(
        None,
        "--prompt-file",
        "-f",
        help="Read the prompt verbatim from a text or Markdown file.",
    ),
    title: Optional[str] = typer.Option(
        None,
        "--title",
        "-t",
        help="Optional explicit project title (derived from prompt if omitted).",
    ),
    template: Optional[str] = typer.Option(
        "cinematic",
        "--template",
        help="Shorts template name under templates/shorts/ (cinematic, documentary, educational).",
    ),
    style: Optional[VisualStyle] = typer.Option(
        None,
        "--style",
        help="Override visual style (cinematic, documentary, educational).",
    ),
    duration: Optional[int] = typer.Option(
        None,
        "--duration",
        min=10,
        max=60,
        help="Target duration in seconds (10-60).",
    ),
    renderer: Optional[str] = typer.Option(
        None,
        "--renderer",
        help="Default rendering backend for project.yaml (code_driven or hyperframes).",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON instead of formatted text.",
    ),
) -> None:
    """Initialize project files, defaults, and SQLite registration."""
    if prompt is not None and prompt_file is not None:
        err_console.print(
            "[red]Error:[/red] Provide either a prompt argument or --prompt-file, not both."
        )
        raise typer.Exit(code=2)

    if prompt_file is not None:
        if not prompt_file.is_file():
            err_console.print(f"[red]Error:[/red] Prompt file not found: {prompt_file}")
            raise typer.Exit(code=1)
        resolved_prompt = prompt_file.read_text(encoding="utf-8")
    elif prompt is not None:
        resolved_prompt = prompt
    else:
        err_console.print(
            "[red]Error:[/red] Provide a prompt string or --prompt-file <path>."
        )
        raise typer.Exit(code=2)

    engine = _build_engine(base_dir)
    try:
        record, config, _ = engine.create_project(
            resolved_prompt,
            title=title,
            template=template,
            visual_style=style,
            target_duration=duration,
            renderer=renderer,
        )
    except (ProjectEngineError, ValueError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "project_id": record.id,
                "title": record.title,
                "status": record.lifecycle_status.value,
                "project_dir": str(record.project_dir),
                "format": config.project.format.value,
                "video": config.video.model_dump(mode="json"),
                "creative": config.creative.model_dump(mode="json"),
                "production": config.production.model_dump(mode="json"),
            }
        )
        return

    console.print(f"[green]Created project[/green] [bold]{record.id}[/bold]")
    console.print(f"Title:    {record.title}")
    console.print(f"Status:   {record.lifecycle_status.value}")
    console.print(
        f"Format:   {config.project.format.value} "
        f"({config.video.width}x{config.video.height}, {config.video.fps}fps, "
        f"{config.video.aspect_ratio}, target {config.video.target_duration}s)"
    )
    console.print(f"Location: {record.project_dir}")


@app.command(
    "list",
    rich_help_panel="Projects",
    help=(
        "List registered projects with ID, title, creation date, format, and status.\n\n"
        "Examples:\n"
        "  studio list\n"
        "  studio list --status draft"
    ),
)
def list_command(
    status: Optional[LifecycleStage] = typer.Option(
        None,
        "--status",
        "-s",
        help="Filter projects by lifecycle status.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON list.",
    ),
) -> None:
    """Display all projects registered in SQLite."""
    engine = _build_engine(base_dir)
    records = engine.list_projects(status=status)

    if json_output:
        _emit_json(
            [
                {
                    "id": rec.id,
                    "title": rec.title,
                    "project_dir": str(rec.project_dir),
                    "format": rec.format,
                    "created_at": rec.created_at.isoformat(),
                    "updated_at": rec.updated_at.isoformat(),
                    "lifecycle_status": rec.lifecycle_status.value,
                    "failed_stage": rec.failed_stage.value if rec.failed_stage else None,
                }
                for rec in records
            ]
        )
        return

    if not records:
        console.print("No projects found.")
        return

    table = Table(title=f"{PRODUCT_NAME} — Projects", box=box.SIMPLE)
    table.add_column("Project ID", style="bold cyan", no_wrap=True)
    table.add_column("Title", overflow="fold")
    table.add_column("Created", no_wrap=True)
    table.add_column("Format", no_wrap=True)
    table.add_column("Status", style="bold", no_wrap=True)

    for rec in records:
        status_label = rec.lifecycle_status.value
        if rec.failed_stage:
            status_label = f"{status_label} ({rec.failed_stage.value})"
        table.add_row(
            rec.id,
            rec.title,
            rec.created_at.strftime("%Y-%m-%d"),
            rec.format,
            status_label,
        )

    console.print(table)


@app.command(
    "show",
    rich_help_panel="Projects",
    help=(
        "Show configuration, original prompt, lifecycle status, and artifacts for a project.\n\n"
        "Example:\n"
        "  studio show mary-celeste-1a2b3c"
    ),
)
def show_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON project details.",
    ),
) -> None:
    """Inspect a project's full details."""
    engine = _build_engine(base_dir)
    try:
        details = engine.show_project(project_id)
    except ProjectNotFoundError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "project_id": details.record.id,
                "title": details.record.title,
                "project_dir": str(details.record.project_dir),
                "lifecycle_status": details.manifest.lifecycle_status.value,
                "failed_stage": (
                    details.manifest.failed_stage.value if details.manifest.failed_stage else None
                ),
                "config": details.config.model_dump(mode="json"),
                "manifest": details.manifest.model_dump(mode="json"),
                "artifacts": [str(p) for p in details.artifacts],
            }
        )
        return

    console.print(f"[bold]Project:[/bold] {details.record.id}")
    console.print(f"[bold]Title:[/bold]   {details.record.title}")
    console.print(f"[bold]Status:[/bold]  {details.manifest.lifecycle_status.value}")
    if details.manifest.failed_stage:
        console.print(f"[bold]Failed Stage:[/bold] {details.manifest.failed_stage.value}")
    console.print(f"[bold]Dir:[/bold]     {details.record.project_dir}")
    console.print("\n[bold]Original Prompt:[/bold]")
    console.print(details.config.creative.original_prompt)

    console.print("\n[bold]Configuration (project.yaml):[/bold]")
    console.print(
        yaml.safe_dump(details.config.model_dump(mode="json"), sort_keys=False).rstrip()
    )

    console.print("\n[bold]Artifacts:[/bold]")
    for rel_path in details.artifacts:
        console.print(f"  - {rel_path}")


@app.command(
    "validate",
    rich_help_panel="Projects",
    help=(
        "Validate required files, schema correctness, asset integrity, and lifecycle consistency.\n\n"
        "Example:\n"
        "  studio validate mary-celeste-1a2b3c"
    ),
)
def validate_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON validation result.",
    ),
) -> None:
    """Run integrity and schema checks on a project."""
    engine = _build_engine(base_dir)
    result = engine.validate_project(project_id)

    if json_output:
        _emit_json(
            {
                "project_id": result.project_id,
                "is_valid": result.is_valid,
                "errors": result.errors,
                "warnings": result.warnings,
            }
        )
        if not result.is_valid:
            raise typer.Exit(code=1)
        return

    for warning in result.warnings:
        console.print(f"[yellow]Warning:[/yellow] {warning}")

    if not result.is_valid:
        err_console.print(f"[red]Validation failed[/red] for project '{project_id}':")
        for error in result.errors:
            err_console.print(f"  - {error}")
        raise typer.Exit(code=1)

    console.print(f"[green]Validation passed[/green] for project '{project_id}'.")


@app.command(
    "status",
    rich_help_panel="Projects",
    help=(
        "Display current lifecycle stage, completed stages, and remaining stages.\n\n"
        "Example:\n"
        "  studio status mary-celeste-1a2b3c"
    ),
)
def status_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON status report.",
    ),
) -> None:
    """Show lifecycle stage progress for a project."""
    engine = _build_engine(base_dir)
    try:
        report = engine.status_project(project_id)
    except ProjectNotFoundError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "project_id": report.project_id,
                "title": report.title,
                "current_stage": report.current_stage.value,
                "failed_stage": report.failed_stage.value if report.failed_stage else None,
                "completed_stages": [s.value for s in report.completed_stages],
                "remaining_stages": [s.value for s in report.remaining_stages],
                "stage_history": [h.model_dump(mode="json") for h in report.stage_history],
            }
        )
        return

    console.print(f"[bold]Project:[/bold]          {report.project_id} ({report.title})")
    console.print(f"[bold]Current Stage:[/bold]    {report.current_stage.value}")
    if report.failed_stage:
        console.print(f"[bold]Failed Stage:[/bold]     {report.failed_stage.value}")
    completed = ", ".join(s.value for s in report.completed_stages) or "none"
    remaining = ", ".join(s.value for s in report.remaining_stages) or "none"
    console.print(f"[bold]Completed Stages:[/bold] {completed}")
    console.print(f"[bold]Remaining Stages:[/bold] {remaining}")

    if report.stage_history:
        console.print("\n[bold]Stage History:[/bold]")
        for entry in report.stage_history:
            from_label = entry.from_stage.value if entry.from_stage else "-"
            line = (
                f"  [{entry.timestamp.strftime('%Y-%m-%d %H:%M:%S')}] "
                f"{entry.event_type}: {from_label} -> {entry.to_stage.value}"
            )
            if entry.error_message:
                line += f" (error: {entry.error_message})"
            elif entry.notes:
                line += f" ({entry.notes})"
            console.print(line)


@app.command(
    "doctor",
    rich_help_panel="System",
    help=(
        "Check that Python, FFmpeg, Node.js, optional providers, and the workspace are ready.\n\n"
        "Example:\n"
        "  studio doctor"
    ),
)
def doctor_command(
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON diagnostics.",
    ),
) -> None:
    """Validate runtime environment prerequisites and optional provider integrations."""
    paths = StudioPaths.resolve(base_dir=base_dir)
    failures: list[str] = []
    checks_data: list[dict[str, str]] = []

    table = Table(title=f"{PRODUCT_NAME} — Environment Doctor")
    table.add_column("Check", style="bold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Details")

    def _add_check(name: str, status: str, details: str) -> None:
        checks_data.append({"check": name, "status": status, "details": details})
        style = {"OK": "green", "WARN": "yellow", "FAIL": "red"}.get(status, "white")
        table.add_row(name, f"[{style}]{status}[/{style}]", details)

    # 1. Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        _add_check("Python", "OK", f"Python {py_ver} ({sys.executable})")
    else:
        _add_check("Python", "FAIL", f"Python {py_ver} (< 3.11 required)")
        failures.append("Python >= 3.11 is required.")

    # 2. Required packages
    for pkg_name in ("typer", "pydantic", "PyYAML", "Pillow", "httpx"):
        try:
            pkg_ver = importlib.metadata.version(pkg_name)
            _add_check(f"Package: {pkg_name}", "OK", f"v{pkg_ver}")
        except importlib.metadata.PackageNotFoundError:
            _add_check(f"Package: {pkg_name}", "FAIL", "Not installed")
            failures.append(f"Missing required package: {pkg_name}")

    # 3. FFmpeg / FFprobe / Node.js rendering runtime
    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        _add_check("FFmpeg", "OK", ffmpeg_path)
    else:
        _add_check("FFmpeg", "WARN", "Not found on PATH (required for rendering).")

    ffprobe_path = shutil.which("ffprobe")
    if ffprobe_path:
        _add_check("FFprobe", "OK", ffprobe_path)
    else:
        _add_check("FFprobe", "WARN", "Not found on PATH (required for render QA).")

    node_path = shutil.which("node")
    three_dir = Path(__file__).resolve().parent / "rendering" / "node" / "node_modules" / "three"
    if node_path and three_dir.is_dir():
        _add_check("Node / Three.js", "OK", f"{node_path} (Three.js installed)")
    elif node_path:
        _add_check(
            "Node / Three.js",
            "WARN",
            f"{node_path} found, but Three.js node_modules missing under rendering/node/",
        )
    else:
        _add_check(
            "Node / Three.js",
            "WARN",
            "Node.js not found (optional unless rendering 'three_scene').",
        )

    hf_info = detect_hyperframes_runtime()
    if hf_info.available:
        browser_note = (
            f", browser={hf_info.chromium_path}"
            if hf_info.chromium_path
            else ", browser=not cached (set HYPERFRAMES_BROWSER_PATH)"
        )
        _add_check(
            "HyperFrames",
            "OK",
            f"v{hf_info.version or 'unknown'} ({hf_info.executable}{browser_note})",
        )
    else:
        _add_check(
            "HyperFrames",
            "WARN",
            hf_info.error or "HyperFrames CLI not installed.",
        )

    # 3b. Creative mode & optional external intelligence credentials
    _add_check(
        "Creative Mode",
        "OK",
        "Coding-agent operator workflow ('studio create' + 'studio creative ...') ready; LLM API keys optional.",
    )
    if os.environ.get("OPENROUTER_API_KEY", "").strip():
        _add_check(
            "OpenRouter API",
            "OK",
            "OPENROUTER_API_KEY is set (optional standalone LLM mode; value redacted).",
        )
    else:
        _add_check(
            "OpenRouter API",
            "WARN",
            "Not set (optional; only needed for standalone unattended 'studio create-from-prompt').",
        )

    search_envs = [
        name for name in ("TAVILY_API_KEY", "BRAVE_API_KEY") if os.environ.get(name, "").strip()
    ]
    if search_envs:
        _add_check(
            "Web Search API",
            "OK",
            f"Configured via {', '.join(search_envs)} (value redacted).",
        )
    else:
        _add_check(
            "Web Search API",
            "WARN",
            "Set TAVILY_API_KEY or BRAVE_API_KEY for web search (or use --no-research).",
        )

    # Shown only once configured: YouTube upload is not part of the normal workflow.
    yt_status = YouTubeOAuthManager().status(verify_live=False)
    if yt_status.connected and yt_status.channel is not None:
        _add_check(
            "YouTube OAuth",
            "OK",
            f"Connected channel '{yt_status.channel.title}' ({yt_status.channel.channel_id}); creds={yt_status.credentials_file}",
        )
    elif yt_status.connected:
        _add_check(
            "YouTube OAuth",
            "OK",
            f"OAuth token stored cleanly at {yt_status.credentials_file}.",
        )
    elif yt_status.client_secrets_configured:
        _add_check(
            "YouTube OAuth",
            "WARN",
            f"Client secrets found ({yt_status.client_secrets_path}); run 'studio youtube connect' to authorize.",
        )

    # 4. Project & state directory permissions
    try:
        paths.ensure_runtime_dirs()
        projects_ok = os.access(paths.projects_dir, os.R_OK | os.W_OK | os.X_OK)
        state_ok = os.access(paths.state_dir, os.R_OK | os.W_OK | os.X_OK)
        if projects_ok and state_ok:
            _add_check(
                "Workspace Permissions",
                "OK",
                f"projects={paths.projects_dir}, state={paths.state_dir}",
            )
        else:
            _add_check(
                "Workspace Permissions",
                "FAIL",
                f"Insufficient RWX permissions on {paths.projects_dir} or {paths.state_dir}",
            )
            failures.append("Insufficient directory permissions for projects/ or state/.")
    except OSError as exc:
        _add_check("Workspace Permissions", "FAIL", str(exc))
        failures.append(f"Directory permission check failed: {exc}")

    # 5. SQLite availability & registry initialization
    try:
        registry = ProjectRegistry(paths.db_path)
        schema_ver = registry.get_schema_version()
        _add_check(
            "SQLite Registry",
            "OK",
            f"sqlite3 v{sqlite3.sqlite_version}, db={paths.db_path}, schema v{schema_ver}",
        )
    except Exception as exc:
        _add_check("SQLite Registry", "FAIL", str(exc))
        failures.append(f"SQLite registry check failed: {exc}")

    if json_output:
        _emit_json({"ok": len(failures) == 0, "checks": checks_data, "failures": failures})
    else:
        console.print(table)
    if failures:
        raise typer.Exit(code=1)


@app.command(
    "render",
    rich_help_panel="Production",
    help=(
        "Render a project's validated storyboard into a vertical MP4.\n\n"
        "Examples:\n"
        "  studio render <project-id>\n"
        "  studio render <project-id> --renderer hyperframes --preview\n"
        "  studio render <project-id> --renderer code_driven\n"
        "  studio render <project-id> --scene hook\n"
        "  studio render <project-id> --output-version v2"
    ),
)
def render_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    renderer: Optional[str] = typer.Option(
        None,
        "--renderer",
        help="Rendering backend override: 'code_driven' or 'hyperframes'.",
    ),
    preview: bool = typer.Option(
        False,
        "--preview",
        help="Render at low-resolution preview dimensions (360x640).",
    ),
    scene: Optional[str] = typer.Option(
        None,
        "--scene",
        help="Render only a single scene by scene_id.",
    ),
    output_version: Optional[str] = typer.Option(
        None,
        "--output-version",
        help="Explicit output version label (e.g. v1, v2).",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Allow overwriting an existing rendered output file.",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        help="Reuse existing valid intermediate scene clips where available.",
    ),
    fps: Optional[int] = typer.Option(
        None,
        "--fps",
        min=12,
        max=60,
        help="Override storyboard frame rate.",
    ),
    with_audio: bool = typer.Option(
        False,
        "--with-audio",
        help="Mux mixed narration/music/SFX track (or generate from narration_script.json) into final MP4.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Execute the configured rendering pipeline for a project."""
    engine = _build_engine(base_dir)
    console.print(
        f"Rendering [bold]{project_id}[/bold] "
        f"({'preview' if preview else 'final'}"
        f"{f', renderer={renderer}' if renderer else ''}"
        f"{f', scene={scene}' if scene else ''}"
        f"{', with-audio' if with_audio else ''})..."
    )
    try:
        outcome = engine.render_project(
            project_id,
            preview=preview,
            scene_id=scene,
            output_version=output_version,
            overwrite=overwrite,
            resume=resume,
            fps=fps,
            with_audio=with_audio,
            renderer_name=renderer,
        )
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Render error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    res = outcome.render_result
    console.print(f"[green]Render completed[/green] -> {res.output_path}")
    console.print(
        f"Video:      {res.width}x{res.height} @ {res.fps}fps, "
        f"{res.duration_seconds:.2f}s ({res.frame_count} frames)"
    )
    console.print(f"Checksum:   {res.output_checksum}")
    console.print(f"Lifecycle:  {outcome.lifecycle_status.value}")

    if outcome.invalidated_approvals:
        console.print("[yellow]Invalidated prior approvals:[/yellow]")
        for msg in outcome.invalidated_approvals:
            console.print(f"  - {msg}")

    if outcome.qa_report is not None:
        qa_status = "[green]PASSED[/green]" if outcome.qa_report.passed else "[red]FAILED[/red]"
        console.print(f"QA Status:  {qa_status} ({outcome.qa_report.summary})")
        if not outcome.qa_report.passed:
            raise typer.Exit(code=1)


@app.command(
    "inspect-render",
    rich_help_panel="Production",
    help=(
        "Inspect rendered MP4 artifacts, FFprobe stream details, and QA results for a project.\n\n"
        "Example:\n"
        "  studio inspect-render <project-id>"
    ),
)
def inspect_render_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Display rendered video stream details and QA report."""
    engine = _build_engine(base_dir)
    try:
        info = engine.inspect_render(project_id)
    except ProjectNotFoundError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(f"[bold]Project:[/bold]    {info.project_id}")
    console.print(f"[bold]Status:[/bold]     {info.manifest.lifecycle_status.value}")
    console.print(f"[bold]Renderer:[/bold]   {info.config.production.renderer or 'none'}")

    if not info.render_files:
        console.print("No rendered MP4 files found under renders/.")
        return

    console.print("\n[bold]Rendered Files:[/bold]")
    for rf in info.render_files:
        console.print(f"  - {rf.name} ({rf.stat().st_size} bytes)")

    if info.probe_info is not None:
        p = info.probe_info
        console.print("\n[bold]Active Video (FFprobe):[/bold]")
        console.print(f"  Path:       {info.active_video}")
        console.print(f"  Resolution: {p.width}x{p.height}")
        console.print(f"  FPS:        {p.fps:.2f}")
        console.print(f"  Duration:   {p.duration_seconds:.3f}s")
        console.print(f"  Codec:      {p.codec_name} ({p.pix_fmt})")
    elif info.probe_error:
        console.print(f"\n[yellow]FFprobe warning:[/yellow] {info.probe_error}")

    if info.qa_report is not None:
        console.print(f"\n[bold]Latest QA Report ({info.qa_report.passed}):[/bold]")
        for item in info.qa_report.checks:
            mark = "[green]PASS[/green]" if item.passed else "[red]FAIL[/red]"
            console.print(f"  {mark} {item.name}: {item.details}")


@audio_app.command("doctor", help="Check TTS providers (Edge TTS, Kokoro) and FFmpeg audio tools.")
def audio_doctor_command() -> None:
    """Inspect audio runtime readiness."""
    table = Table(title=f"{PRODUCT_NAME} — Audio Doctor")
    table.add_column("Check", style="bold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Details")

    for provider_name in ("edge_tts", "kokoro"):
        prov = resolve_tts_provider(provider_name)
        ok, detail = prov.health_check()
        status_str = "[green]OK[/green]" if ok else "[yellow]WARN[/yellow]"
        table.add_row(f"TTS: {provider_name}", status_str, detail)

    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    table.add_row(
        "FFmpeg",
        "[green]OK[/green]" if ffmpeg_path else "[red]FAIL[/red]",
        ffmpeg_path or "Not found on PATH",
    )
    table.add_row(
        "FFprobe",
        "[green]OK[/green]" if ffprobe_path else "[red]FAIL[/red]",
        ffprobe_path or "Not found on PATH",
    )
    console.print(table)
    if not ffmpeg_path or not ffprobe_path:
        raise typer.Exit(code=1)


@audio_app.command(
    "setup-kokoro",
    help="Explicitly download and cache Kokoro ONNX model and voices files for local CPU TTS.",
)
def audio_setup_kokoro_command(
    variant: str = typer.Option("int8", "--variant", help="Model precision variant: int8 or fp32."),
    force: bool = typer.Option(False, "--force", help="Re-download even if cached files exist."),
) -> None:
    """Download optional Kokoro ONNX model files on explicit request."""
    try:
        model_path, voices_path = setup_kokoro_models(variant=variant, force=force)
    except TTSProviderError as exc:
        err_console.print(f"[red]Kokoro setup error:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print("[green]Kokoro models ready[/green]")
    console.print(f"Model:  {model_path}")
    console.print(f"Voices: {voices_path}")


@audio_app.command("voices", help="List available voices for a TTS provider.")
def audio_voices_command(
    provider: str = typer.Option("edge_tts", "--provider", help="Provider: edge_tts or kokoro."),
    language: Optional[str] = typer.Option(None, "--language", "-l", help="Filter by language prefix (e.g. en-US)."),
    limit: int = typer.Option(40, "--limit", min=1, max=500, help="Maximum voices to display."),
) -> None:
    """Display available voices from the requested TTS provider."""
    try:
        prov = resolve_tts_provider(provider)
        voices = prov.list_voices(language=language)
    except TTSProviderError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    table = Table(title=f"Voices ({provider})")
    table.add_column("Voice ID", style="bold cyan", no_wrap=True)
    table.add_column("Language", no_wrap=True)
    table.add_column("Gender", no_wrap=True)
    table.add_column("Name")

    for v in voices[:limit]:
        table.add_row(v.voice_id, v.language, v.gender or "-", v.name)
    console.print(table)
    if len(voices) > limit:
        console.print(f"Showing {limit} of {len(voices)} voices (use --limit or --language to narrow).")


@audio_app.command("generate", help="Synthesize narration segments and timed subtitles for a project.")
def audio_generate_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    script_file: Optional[Path] = typer.Option(None, "--script-file", "-s", help="Path to narration script JSON."),
    provider: Optional[str] = typer.Option(None, "--provider", help="Override TTS provider (edge_tts or kokoro)."),
    voice: Optional[str] = typer.Option(None, "--voice", help="Override voice ID."),
    subtitle_mode: str = typer.Option("phrase", "--subtitle-mode", help="Caption mode: sentence, phrase, or word_highlight."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override studio workspace base directory."),
) -> None:
    """Generate cached narration audio and SRT/VTT/JSON subtitles."""
    engine = _build_engine(base_dir)
    try:
        outcome = engine.generate_audio(
            project_id,
            script_file=script_file,
            provider=provider,
            voice=voice,
            subtitle_mode=subtitle_mode,  # type: ignore[arg-type]
        )
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Audio generation error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    cached_count = sum(1 for seg in outcome.segments if seg.cached)
    console.print(f"[green]Narration generated[/green] for [bold]{project_id}[/bold]")
    console.print(f"Provider: {outcome.script.provider.value} ({outcome.script.voice})")
    console.print(f"Segments: {len(outcome.segments)} ({cached_count} reused from cache)")
    for fmt, path in sorted(outcome.subtitle_files.items()):
        console.print(f"Subtitle ({fmt}): {path}")


@audio_app.command("mix", help="Mix narration, background music, and SFX into final_mix.wav and run Audio QA.")
def audio_mix_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    music: Optional[Path] = typer.Option(None, "--music", help="Optional local background music file."),
    music_volume: float = typer.Option(0.25, "--music-volume", min=0.0, max=2.0, help="Music gain multiplier."),
    music_loop: bool = typer.Option(False, "--music-loop", help="Loop music track to cover target duration."),
    ducking: bool = typer.Option(True, "--ducking/--no-ducking", help="Duck music under narration."),
    sfx: Optional[list[Path]] = typer.Option(None, "--sfx", help="Optional local SFX file(s) placed at 0s (use mix_spec.json for per-scene offsets)."),
    duration: Optional[float] = typer.Option(None, "--duration", min=0.5, max=60.0, help="Override target mix duration in seconds."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override studio workspace base directory."),
) -> None:
    """Compose final 48kHz stereo WAV mix and run technical AudioQualityAuditor."""
    engine = _build_engine(base_dir)
    sfx_tuples = [(p, 0.0, None, None) for p in (sfx or [])]
    try:
        outcome = engine.mix_audio(
            project_id,
            music_file=music,
            music_volume=music_volume,
            music_loop=music_loop,
            ducking_enabled=ducking,
            sfx_configs=sfx_tuples or None,
            target_duration=duration,
        )
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Audio mix error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    qa = outcome.qa_report
    console.print(f"[green]Audio mix completed[/green] -> {outcome.mix_path}")
    console.print(
        f"Format:   {qa.sample_rate} Hz, {qa.channels}ch, {qa.duration_seconds:.3f}s "
        f"(LUFS={qa.integrated_lufs}, max_peak={qa.max_volume_db} dB)"
    )
    qa_badge = "[green]PASSED[/green]" if qa.passed else "[red]FAILED[/red]"
    console.print(f"Audio QA: {qa_badge} ({qa.summary})")
    if not qa.passed:
        raise typer.Exit(code=1)


@audio_app.command("inspect", help="Inspect generated narration segments, subtitles, audio mix, and QA report.")
def audio_inspect_command(
    project_id: str = typer.Argument(..., help="Unique project identifier."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override studio workspace base directory."),
) -> None:
    """Display audio manifest and QA summary for a project."""
    engine = _build_engine(base_dir)
    try:
        manifest, qa_report = engine.inspect_audio(project_id)
    except ProjectNotFoundError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(f"[bold]Project:[/bold]  {project_id}")
    console.print(f"[bold]Mode:[/bold]     {manifest.audio_mode}")
    console.print(f"[bold]Provider:[/bold] {manifest.provider.value if manifest.provider else 'none'} ({manifest.voice or '-'})")
    console.print(f"[bold]Segments:[/bold] {len(manifest.narration_segments)}")
    for seg in manifest.narration_segments:
        console.print(
            f"  - {seg.segment_id}: {seg.duration_seconds:.2f}s "
            f"(cached={seg.cached}, words={len(seg.word_timings)}) -> {seg.audio_path}"
        )
    if manifest.subtitles:
        console.print("[bold]Subtitles:[/bold]")
        for fmt, rel in sorted(manifest.subtitles.items()):
            console.print(f"  - {fmt}: {rel}")
    if manifest.mix_output:
        console.print(f"[bold]Mix Output:[/bold] {manifest.mix_output} (sha256={manifest.mix_checksum[:12] if manifest.mix_checksum else '-'})")
    if qa_report is not None:
        console.print(f"\n[bold]Audio QA ({qa_report.passed}):[/bold]")
        for item in qa_report.checks:
            mark = "[green]PASS[/green]" if item.passed else "[red]FAIL[/red]"
            console.print(f"  {mark} {item.name}: {item.details}")
        console.print(f"  Note: {qa_report.disclaimer}")


@app.command(
    "create-from-prompt",
    rich_help_panel="Projects",
    help=(
        "Generate creative brief, research report, narration script, storyboard, and production plan "
        "from one natural-language prompt, then pause for human review.\n\n"
        "Examples:\n"
        '  studio create-from-prompt "Create a mysterious documentary Short about unexplained signals from space."\n'
        '  studio create-from-prompt "Explain how pulsar clocks work" --duration 45 --no-research'
    ),
)
def create_from_prompt_command(
    prompt: Optional[str] = typer.Argument(
        None,
        help="Natural-language creative prompt.",
    ),
    prompt_file: Optional[Path] = typer.Option(
        None,
        "--prompt-file",
        "-f",
        help="Read the prompt verbatim from a text or Markdown file.",
    ),
    duration: Optional[int] = typer.Option(
        None,
        "--duration",
        min=10,
        max=60,
        help="Target duration in seconds (10-60).",
    ),
    language: Optional[str] = typer.Option(
        None,
        "--language",
        help="Target language code (e.g. en-US).",
    ),
    style: Optional[VisualStyle] = typer.Option(
        None,
        "--style",
        help="Visual style (cinematic, documentary, educational).",
    ),
    renderer: Optional[str] = typer.Option(
        None,
        "--renderer",
        help="Preferred rendering backend (code_driven or hyperframes).",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        help="OpenRouter model identifier (e.g. openai/gpt-4o-mini).",
    ),
    provider: str = typer.Option(
        "openrouter",
        "--provider",
        help="Optional standalone LLM provider backend (openrouter). Coding agents can use 'studio creative' instead.",
    ),
    research: Optional[bool] = typer.Option(
        None,
        "--research/--no-research",
        help="Force external web research on or off (default: inferred from brief).",
    ),
    search_provider: Optional[str] = typer.Option(
        None,
        "--search-provider",
        help="Web search provider (tavily or brave).",
    ),
    voice: str = typer.Option(
        "en-US-AndrewNeural",
        "--voice",
        help="Target TTS voice used to compute spoken-word duration budget.",
    ),
    speed: float = typer.Option(
        1.05,
        "--speed",
        min=0.5,
        max=2.0,
        help="Target narration speed multiplier used for duration budgeting.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON summary.",
    ),
) -> None:
    """Create a project and run the full creative planning pipeline."""
    if prompt is not None and prompt_file is not None:
        err_console.print("[red]Error:[/red] Provide either a prompt argument or --prompt-file, not both.")
        raise typer.Exit(code=2)

    if prompt_file is not None:
        if not prompt_file.is_file():
            err_console.print(f"[red]Error:[/red] Prompt file not found: {prompt_file}")
            raise typer.Exit(code=1)
        resolved_prompt = prompt_file.read_text(encoding="utf-8")
    elif prompt is not None:
        resolved_prompt = prompt
    else:
        err_console.print("[red]Error:[/red] Provide a prompt string or --prompt-file.")
        raise typer.Exit(code=2)

    if provider.strip().lower() != "openrouter":
        err_console.print(
            f"[red]Error:[/red] Unsupported LLM provider '{provider}'. Supported: openrouter."
        )
        raise typer.Exit(code=1)

    if renderer is not None and renderer not in ("code_driven", "hyperframes"):
        err_console.print(
            f"[red]Error:[/red] Unsupported renderer '{renderer}'. Supported: code_driven, hyperframes."
        )
        raise typer.Exit(code=1)

    engine = _build_engine(base_dir)
    try:
        result = engine.create_from_prompt(
            resolved_prompt,
            duration_seconds=duration,
            language=language,
            visual_style=style,
            renderer=renderer,  # type: ignore[arg-type]
            research_enabled=research,
            search_provider_name=search_provider,
            model=model,
            tts_provider=TTSProviderType.EDGE_TTS,
            tts_voice=voice,
            tts_speed=speed,
        )
    except ProjectEngineError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "project_id": result.project_id,
                "title": result.brief.project_title,
                "lifecycle_status": result.lifecycle_status.value,
                "sources_count": len(result.research.sources),
                "claims_count": len(result.research.claims),
                "script_estimated_seconds": result.script.estimated_total_duration_seconds,
                "storyboard_scenes": len(result.storyboard.scenes),
                "render_backend": result.production_plan.render_backend,
                "ready_for_human_review": result.production_plan.ready_for_human_review,
            }
        )
        return

    console.print("[green]Creative intelligence plan generated.[/green]")
    console.print(f"[bold]Project ID:[/bold]      {result.project_id}")
    console.print(f"[bold]Title:[/bold]           {result.brief.project_title}")
    console.print(f"[bold]Lifecycle Stage:[/bold] {result.lifecycle_status.value} (paused for human review)")
    console.print(
        f"[bold]Research:[/bold]        {len(result.research.sources)} sources, "
        f"{len(result.research.claims)} claims"
    )
    console.print(
        f"[bold]Script Timing:[/bold]   {result.script.estimated_total_duration_seconds:.2f}s / "
        f"{result.script.target_duration_seconds}s ({len(result.script.segments)} segments)"
    )
    console.print(
        f"[bold]Storyboard:[/bold]      {len(result.storyboard.scenes)} scenes "
        f"(total {result.storyboard.total_duration:.2f}s, backend={result.production_plan.render_backend})"
    )
    console.print(
        f"[dim]Inspect with: studio inspect-creative {result.project_id}[/dim]"
    )


@app.command(
    "inspect-creative",
    rich_help_panel="Creative development",
    help=(
        "Inspect creative artifacts (brief, research, script, storyboard, production plan) "
        "and check downstream dependency staleness.\n\n"
        "Example:\n"
        "  studio inspect-creative <project-id>"
    ),
)
def inspect_creative_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit full machine-readable JSON bundle.",
    ),
) -> None:
    """Summarize creative intelligence outputs and provenance status."""
    engine = _build_engine(base_dir)
    try:
        bundle = engine.inspect_creative(project_id)
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "project_id": bundle.project_id,
                "metadata": bundle.metadata.model_dump(mode="json"),
                "brief": bundle.brief.model_dump(mode="json") if bundle.brief else None,
                "research": bundle.research.model_dump(mode="json") if bundle.research else None,
                "script": bundle.script.model_dump(mode="json") if bundle.script else None,
                "storyboard": bundle.storyboard.model_dump(mode="json") if bundle.storyboard else None,
                "production_plan": (
                    bundle.production_plan.model_dump(mode="json") if bundle.production_plan else None
                ),
            }
        )
        return

    meta = bundle.metadata
    console.print(f"[bold]Project ID:[/bold]       {bundle.project_id}")
    console.print(f"[bold]LLM:[/bold]              {meta.llm_provider} ({meta.llm_model})")
    console.print(f"[bold]Search Provider:[/bold]  {meta.research_provider or 'none'}")
    console.print(f"[bold]Prompt Version:[/bold]   {meta.prompt_template_version}")

    if bundle.brief is not None:
        console.print(f"\n[bold cyan]Brief[/bold cyan] — {bundle.brief.project_title}")
        console.print(f"  Topic:      {bundle.brief.topic}")
        console.print(
            f"  Format:     {bundle.brief.content_format} | {bundle.brief.target_duration_seconds}s "
            f"| {bundle.brief.language} | renderer={bundle.brief.renderer_preference}"
        )
        console.print(f"  Direction:  {bundle.brief.visual_direction}")
        if bundle.brief.clarification_questions:
            console.print(f"  Questions:  {'; '.join(bundle.brief.clarification_questions)}")

    if bundle.research is not None:
        console.print(
            f"\n[bold cyan]Research[/bold cyan] (performed={bundle.research.research_performed}, "
            f"sources={len(bundle.research.sources)}, claims={len(bundle.research.claims)})"
        )
        for src in bundle.research.sources:
            console.print(f"  - \\[{src.source_id}] {src.title} ({src.url})")
        for claim in bundle.research.claims:
            refs = ", ".join(claim.supporting_source_ids) or "none"
            console.print(f"  - \\[{claim.status.value}] {claim.statement} (sources: {refs})")

    if bundle.script is not None:
        console.print(
            f"\n[bold cyan]Script[/bold cyan] — {bundle.script.estimated_total_duration_seconds:.2f}s / "
            f"{bundle.script.target_duration_seconds}s ({len(bundle.script.segments)} segments)"
        )
        for seg in bundle.script.segments:
            console.print(
                f"  - {seg.id} \\[{seg.role}] -> {seg.scene_id} "
                f"(~{seg.estimated_duration_seconds:.2f}s): {seg.text}"
            )

    if bundle.storyboard is not None:
        console.print(
            f"\n[bold cyan]Storyboard[/bold cyan] — {len(bundle.storyboard.scenes)} scenes "
            f"({bundle.storyboard.total_duration:.2f}s)"
        )
        for sc in bundle.storyboard.scenes:
            console.print(
                f"  - {sc.order}. {sc.scene_id} ({sc.scene_type.value}, {sc.duration:.2f}s): "
                f"{sc.on_screen_text or sc.visual_description}"
            )

    if bundle.production_plan is not None:
        plan = bundle.production_plan
        console.print(
            f"\n[bold cyan]Production Plan[/bold cyan] — backend={plan.render_backend}, "
            f"{plan.width}x{plan.height}@{plan.fps}fps, subtitles={plan.subtitle_mode}"
        )
        console.print(
            f"  Assets: {len(plan.required_visual_assets)} required, "
            f"reusable={len(plan.reusable_asset_ids)}, "
            f"imagery_scenes={plan.scenes_requiring_imagery}"
        )
        if plan.risks:
            for risk in plan.risks:
                console.print(f"  [yellow]RISK ({risk.severity}):[/yellow] {risk.code} — {risk.description}")

    dep_table = Table(title="Creative Artifacts & Dependency State", box=box.ROUNDED)
    dep_table.add_column("Artifact", style="bold")
    dep_table.add_column("Ver")
    dep_table.add_column("SHA-256")
    dep_table.add_column("Status")
    for name, rec in meta.artifacts.items():
        status_txt = (
            "[green]FRESH[/green]"
            if not rec.stale
            else f"[yellow]STALE[/yellow] ({rec.stale_reason or 'upstream changed'})"
        )
        dep_table.add_row(name, f"v{rec.version}", rec.sha256[:12], status_txt)
    console.print(dep_table)


@app.command(
    "revise",
    rich_help_panel="Creative development",
    help=(
        "Revise an individual creative artifact (brief, research, script, storyboard, "
        "production_plan), archive the previous version, and selectively mark dependents stale.\n\n"
        "Examples:\n"
        "  studio revise <project-id> --artifact brief --renderer code_driven\n"
        "  studio revise <project-id> --artifact script --json-file edited_script.json\n"
        "  studio revise <project-id> --check-only"
    ),
)
def revise_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    artifact: Optional[str] = typer.Option(
        None,
        "--artifact",
        help="Artifact to revise: brief, research, script, storyboard, production_plan.",
    ),
    title: Optional[str] = typer.Option(None, "--title", help="Update brief project_title."),
    duration: Optional[int] = typer.Option(
        None,
        "--duration",
        min=10,
        max=60,
        help="Update brief target_duration_seconds (10-60).",
    ),
    renderer: Optional[str] = typer.Option(
        None,
        "--renderer",
        help="Update brief renderer_preference (code_driven or hyperframes).",
    ),
    visual_direction: Optional[str] = typer.Option(
        None,
        "--visual-direction",
        help="Update brief visual_direction.",
    ),
    json_file: Optional[Path] = typer.Option(
        None,
        "--json-file",
        help="Replace the target artifact with validated JSON from this file.",
    ),
    check_only: bool = typer.Option(
        False,
        "--check-only",
        help="Only inspect on-disk checksums and mark stale dependents without editing.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable JSON revision & staleness report.",
    ),
) -> None:
    """Revise a creative artifact or refresh dependency staleness state."""
    engine = _build_engine(base_dir)
    if check_only:
        try:
            meta = engine.check_creative_dependencies(project_id)
        except (ProjectNotFoundError, ProjectEngineError) as exc:
            err_console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        stale = [k for k, v in meta.artifacts.items() if v.stale]
        if json_output:
            _emit_json(
                {
                    "project_id": project_id,
                    "stale_artifacts": stale,
                    "metadata": meta.model_dump(mode="json"),
                }
            )
            return
        if stale:
            console.print(f"[yellow]Stale artifacts detected:[/yellow] {', '.join(stale)}")
        else:
            console.print("[green]All creative artifacts are up to date.[/green]")
        return

    valid_artifacts = ("brief", "research", "script", "storyboard", "production_plan")
    if artifact is None or artifact not in valid_artifacts:
        err_console.print(
            f"[red]Error:[/red] --artifact must be one of {', '.join(valid_artifacts)} (or pass --check-only)."
        )
        raise typer.Exit(code=2)

    if renderer is not None and renderer not in ("code_driven", "hyperframes"):
        err_console.print(f"[red]Error:[/red] Unsupported renderer '{renderer}'.")
        raise typer.Exit(code=1)

    new_payload = None
    if json_file is not None:
        if not json_file.is_file():
            err_console.print(f"[red]Error:[/red] JSON file not found: {json_file}")
            raise typer.Exit(code=1)
        new_payload = json.loads(json_file.read_text(encoding="utf-8"))

    updates: dict[str, object] = {}
    if title is not None:
        updates["project_title"] = title
    if duration is not None:
        updates["target_duration_seconds"] = duration
    if renderer is not None:
        updates["renderer_preference"] = renderer
    if visual_direction is not None:
        updates["visual_direction"] = visual_direction

    if new_payload is None and not updates:
        err_console.print(
            "[red]Error:[/red] Provide --json-file or at least one field flag (--title, --duration, --renderer, --visual-direction)."
        )
        raise typer.Exit(code=2)

    if updates and artifact != "brief":
        err_console.print(
            "[red]Error:[/red] Inline flags (--title, --duration, --renderer, --visual-direction) apply to --artifact brief. "
            "Use --json-file for other artifacts."
        )
        raise typer.Exit(code=2)

    try:
        meta = engine.revise_creative(
            project_id,
            artifact=artifact,  # type: ignore[arg-type]
            updates=updates or None,
            new_payload=new_payload,
        )
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    rev_rec = meta.artifacts[artifact]
    stale = [f"{name} ({rec.stale_reason})" for name, rec in meta.artifacts.items() if rec.stale]
    if json_output:
        _emit_json(
            {
                "project_id": project_id,
                "revised_artifact": artifact,
                "version": rev_rec.version,
                "stale_artifacts": [k for k, v in meta.artifacts.items() if v.stale],
                "metadata": meta.model_dump(mode="json"),
            }
        )
        return
    console.print(f"[green]Revised '{artifact}' to v{rev_rec.version}.[/green]")
    if stale:
        console.print("[yellow]Invalidated downstream dependents:[/yellow]")
        for item in stale:
            console.print(f"  - {item}")
    else:
        console.print("No downstream artifacts invalidated.")


@creative_app.command(
    "research",
    help=(
        "Execute web research queries for an existing project and store deduplicated sources "
        "without requiring any LLM provider.\n\n"
        "Example:\n"
        '  studio creative research <project-id> --query "fast radio bursts" --json'
    ),
)
def creative_research_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    query: list[str] = typer.Option(
        ...,
        "--query",
        "-q",
        help="Search query to run (repeatable).",
    ),
    provider: Optional[str] = typer.Option(
        None,
        "--provider",
        help="Web search provider (tavily or brave).",
    ),
    max_results: int = typer.Option(
        4,
        "--max-results",
        min=1,
        max=10,
        help="Maximum search results per query (1-10).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit retrieved sources as JSON.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Run web search and persist creative/research_sources.json for agent synthesis."""
    engine = _build_engine(base_dir)
    try:
        sources = engine.gather_creative_research(
            project_id,
            queries=query,
            search_provider_name=provider,
            max_results_per_query=max_results,
        )
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "project_id": project_id,
                "sources": [s.model_dump(mode="json") for s in sources],
            }
        )
        return

    console.print(f"[green]Stored {len(sources)} deduplicated source(s).[/green]")
    for src in sources:
        console.print(f"  - \\[{src.source_id}] {src.title} ({src.url})")


@creative_app.command(
    "budget",
    help=(
        "Compute voice-calibrated spoken-word budget deterministically for a project.\n\n"
        "Example:\n"
        "  studio creative budget <project-id> --duration 30 --voice en-US-AndrewNeural --json"
    ),
)
def creative_budget_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    duration: Optional[float] = typer.Option(
        None,
        "--duration",
        min=10.0,
        max=60.0,
        help="Override target duration in seconds (10-60).",
    ),
    voice: str = typer.Option(
        "en-US-AndrewNeural",
        "--voice",
        help="TTS voice ID for speaking-rate calculation.",
    ),
    speed: float = typer.Option(
        1.05,
        "--speed",
        min=0.5,
        max=2.0,
        help="Speaking speed multiplier.",
    ),
    segments: int = typer.Option(
        4,
        "--segments",
        min=1,
        max=24,
        help="Planned narration segment count.",
    ),
    avg_pause_ms: int = typer.Option(
        250,
        "--avg-pause-ms",
        min=0,
        max=5000,
        help="Average pause duration per segment in milliseconds.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit WordBudget as JSON.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Compute spoken-word timing budget without external API calls."""
    engine = _build_engine(base_dir)
    try:
        budget = engine.compute_creative_budget(
            project_id,
            duration_seconds=duration,
            voice=voice,
            speed=speed,
            segment_count=segments,
            avg_pause_ms=avg_pause_ms,
        )
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(budget.model_dump(mode="json"))
        return

    console.print(
        f"[bold]Word Budget:[/bold] recommended={budget.recommended_words}, max={budget.max_words} "
        f"(available={budget.available_speech_seconds:.2f}s @ {budget.effective_words_per_second:.2f} wps)"
    )


@creative_app.command(
    "commit",
    help=(
        "Validate and commit agent-authored brief, optional research, script, and storyboard JSON files, "
        "build ProductionPlan deterministically, and advance lifecycle to storyboard for human review.\n\n"
        "Example:\n"
        "  studio creative commit <project-id> --brief-file b.json --script-file s.json "
        "--storyboard-file sb.json --research-file r.json --json"
    ),
)
def creative_commit_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    brief_file: Path = typer.Option(..., "--brief-file", help="Path to CreativeBriefSpec JSON."),
    script_file: Path = typer.Option(..., "--script-file", help="Path to ScriptPlan JSON."),
    storyboard_file: Path = typer.Option(
        ..., "--storyboard-file", help="Path to CreativeStoryboardPlan JSON."
    ),
    research_file: Optional[Path] = typer.Option(
        None,
        "--research-file",
        help="Optional path to ResearchReport JSON (verified against stored sources when present).",
    ),
    operator: str = typer.Option(
        "coding_agent",
        "--operator",
        help="Recorded creative operator name (e.g. coding_agent).",
    ),
    operator_model: str = typer.Option(
        "agent",
        "--operator-model",
        help="Recorded operator or session identifier.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit committed package summary as JSON.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Validate and persist coding-agent-authored creative artifacts without an LLM API."""
    engine = _build_engine(base_dir)
    try:
        result = engine.commit_creative_package(
            project_id,
            brief_file=brief_file,
            script_file=script_file,
            storyboard_file=storyboard_file,
            research_file=research_file,
            operator=operator,
            operator_model=operator_model,
        )
    except (ProjectNotFoundError, ProjectEngineError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "project_id": result.project_id,
                "title": result.brief.project_title,
                "lifecycle_status": result.lifecycle_status.value,
                "operator": result.metadata.llm_provider,
                "operator_model": result.metadata.llm_model,
                "sources_count": len(result.research.sources),
                "claims_count": len(result.research.claims),
                "script_estimated_seconds": result.script.estimated_total_duration_seconds,
                "storyboard_scenes": len(result.storyboard.scenes),
                "render_backend": result.production_plan.render_backend,
                "ready_for_human_review": result.production_plan.ready_for_human_review,
            }
        )
        return

    console.print("[green]Creative package validated and committed.[/green]")
    console.print(f"[bold]Project ID:[/bold]      {result.project_id}")
    console.print(f"[bold]Lifecycle Stage:[/bold] {result.lifecycle_status.value} (paused for human review)")
    console.print(f"[bold]Operator:[/bold]        {result.metadata.llm_provider} ({result.metadata.llm_model})")


def _parse_kv_pairs(
    items: list[str],
    *,
    flag_name: str,
    json_output: bool,
) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            msg = f"Invalid {flag_name} '{item}'. Expected format: <artifact>=<value>."
            if json_output:
                _emit_json({"error": msg, "error_type": "validation_failure", "exit_code": 2})
            else:
                err_console.print(f"[red]Error:[/red] {msg}")
            raise typer.Exit(code=2)
        key, val = item.split("=", 1)
        art = key.strip()
        if art not in ARTIFACT_ORDER:
            msg = f"Unknown artifact '{art}' in {flag_name}. Supported: {', '.join(ARTIFACT_ORDER)}."
            if json_output:
                _emit_json({"error": msg, "error_type": "validation_failure", "exit_code": 2})
            else:
                err_console.print(f"[red]Error:[/red] {msg}")
            raise typer.Exit(code=2)
        parsed[art] = val.strip()
    return parsed


@creative_app.command(
    "plan",
    help=(
        "Analyze creative artifact checksums and compute the minimal deterministic regeneration plan.\n\n"
        "Exit codes: 0=success, 5=project not found, 1=missing metadata/internal error.\n\n"
        "Example:\n"
        "  studio creative plan <project-id> --json"
    ),
)
def creative_plan_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable RegenerationPlan JSON.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Compute dependency freshness and ordered minimal regeneration sequence."""
    engine = _build_engine(base_dir)
    try:
        plan = engine.plan_creative_regeneration(project_id)
    except ProjectNotFoundError as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "project_not_found", "exit_code": 5})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=5) from exc
    except (MissingCreativeMetadataError, RegenerationError, ProjectEngineError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "internal_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(plan.model_dump(mode="json"))
        return

    console.print(f"[bold]Project ID:[/bold]             {plan.project_id}")
    console.print(f"[bold]Plan ID:[/bold]                {plan.plan_id}")
    console.print(f"[bold]Ready for Human Review:[/bold] {plan.ready_for_human_review}")
    console.print(f"[bold]Summary:[/bold]                {plan.summary}")
    console.print(f"[bold]Fresh:[/bold]                  {', '.join(plan.fresh_artifacts) or 'none'}")
    console.print(f"[bold]Stale:[/bold]                  {', '.join(plan.stale_artifacts) or 'none'}")
    console.print(f"[bold]Missing:[/bold]                {', '.join(plan.missing_artifacts) or 'none'}")
    if plan.regeneration_sequence:
        console.print("[bold]Minimal Regeneration Sequence:[/bold]")
        for step in plan.regeneration_sequence:
            console.print(f"  {step.order}. {step.artifact} ({step.reason})")


@creative_app.command(
    "contract",
    help=(
        "Generate a scoped machine-readable authoring contract for one creative artifact.\n\n"
        "Exit codes: 0=success, 2=invalid artifact name, 5=project not found, 1=internal error.\n\n"
        "Example:\n"
        "  studio creative contract <project-id> storyboard --json"
    ),
)
def creative_contract_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    artifact: str = typer.Argument(
        ...,
        help="Target artifact: brief, research, script, storyboard, or production_plan.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit machine-readable ArtifactAuthoringContract JSON.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Emit scoped upstream context, constraints, hashes, and output schema for an artifact."""
    if artifact not in ARTIFACT_ORDER:
        msg = f"Unsupported artifact '{artifact}'. Supported: {', '.join(ARTIFACT_ORDER)}."
        if json_output:
            _emit_json({"error": msg, "error_type": "validation_failure", "exit_code": 2})
        else:
            err_console.print(f"[red]Error:[/red] {msg}")
        raise typer.Exit(code=2)

    engine = _build_engine(base_dir)
    try:
        contract = engine.creative_contract(
            project_id,
            artifact=artifact,  # type: ignore[arg-type]
        )
    except ProjectNotFoundError as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "project_not_found", "exit_code": 5})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=5) from exc
    except (MissingCreativeMetadataError, RegenerationError, ProjectEngineError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "internal_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(contract.model_dump(mode="json"))
        return

    console.print(f"[bold]Contract:[/bold]    {contract.artifact_name} (status={contract.current_status})")
    console.print(f"[bold]Output Path:[/bold] {contract.expected_file_path}")
    console.print(f"[bold]Upstreams:[/bold]   {', '.join(contract.upstream_artifacts.keys()) or 'none'}")
    console.print("[bold]Validation Requirements:[/bold]")
    for req in contract.validation_requirements:
        console.print(f"  - {req}")


@creative_app.command(
    "regenerate",
    help=(
        "Deterministically coordinate dependency validation, atomic multi-artifact commits, "
        "history archiving, and regeneration plan recalculation.\n\n"
        "Exit codes:\n"
        "  0 = Coherent or regeneration succeeded\n"
        "  1 = Internal error or missing metadata\n"
        "  2 = Validation failure\n"
        "  3 = Missing required drafts (or --check-only with stale/missing artifacts)\n"
        "  4 = Stale dependency conflict\n"
        "  5 = Project not found\n\n"
        "Examples:\n"
        "  studio creative regenerate <project-id> --check-only --json\n"
        "  studio creative regenerate <project-id> --auto-plan --json\n"
        "  studio creative regenerate <project-id> --draft storyboard=sb.json --auto-plan --json"
    ),
)
def creative_regenerate_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    draft: list[str] = typer.Option(
        [],
        "--draft",
        help="Draft artifact JSON mapping in <artifact>=<path> form (repeatable).",
    ),
    expected_hash: list[str] = typer.Option(
        [],
        "--expected-hash",
        help="Optimistic upstream SHA-256 lock in <artifact>=<sha256> form (repeatable).",
    ),
    auto_plan: bool = typer.Option(
        False,
        "--auto-plan",
        help="Deterministically recompute ProductionPlan when all 4 upstream artifacts are fresh.",
    ),
    check_only: bool = typer.Option(
        False,
        "--check-only",
        help="Analyze dependencies and validate present artifacts without modifying any files.",
    ),
    operator: str = typer.Option(
        "coding_agent",
        "--operator",
        help="Recorded creative operator name.",
    ),
    operator_model: str = typer.Option(
        "agent",
        "--operator-model",
        help="Recorded operator or session identifier.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit ANSI-free JSON result / error diagnostics.",
    ),
    base_dir: Optional[Path] = typer.Option(
        None,
        "--base-dir",
        help="Override studio workspace base directory.",
    ),
) -> None:
    """Coordinate selective regeneration cleanly without calling an LLM."""
    raw_drafts = _parse_kv_pairs(draft, flag_name="--draft", json_output=json_output)
    draft_files: dict[ArtifactName, Path] = {
        k: Path(v)  # type: ignore[misc]
        for k, v in raw_drafts.items()
    }
    parsed_hashes = _parse_kv_pairs(
        expected_hash, flag_name="--expected-hash", json_output=json_output
    )

    engine = _build_engine(base_dir)
    try:
        outcome = engine.regenerate_creative(
            project_id,
            draft_files=draft_files or None,
            expected_hashes=parsed_hashes or None,
            auto_plan=auto_plan,
            check_only=check_only,
            operator=operator,
            operator_model=operator_model,
        )
    except ProjectNotFoundError as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "project_not_found", "exit_code": 5})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=5) from exc
    except ValidationFailureError as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "validation_failure", "exit_code": 2})
        else:
            err_console.print(f"[red]Validation Error:[/red] {exc}")
        raise typer.Exit(code=2) from exc
    except MissingDraftsError as exc:
        if json_output:
            _emit_json(
                {
                    "error": str(exc),
                    "error_type": "missing_required_drafts",
                    "exit_code": 3,
                    "plan": exc.plan.model_dump(mode="json"),
                }
            )
        else:
            err_console.print(f"[yellow]Drafts Required:[/yellow] {exc}")
        raise typer.Exit(code=3) from exc
    except StaleDependencyConflictError as exc:
        if json_output:
            _emit_json(
                {"error": str(exc), "error_type": "stale_dependency_conflict", "exit_code": 4}
            )
        else:
            err_console.print(f"[red]Dependency Conflict:[/red] {exc}")
        raise typer.Exit(code=4) from exc
    except (MissingCreativeMetadataError, RegenerationError, ProjectEngineError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "internal_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if check_only and not outcome.plan.ready_for_human_review:
        if json_output:
            payload = outcome.model_dump(mode="json")
            payload["exit_code"] = 3
            _emit_json(payload)
        else:
            console.print(f"[yellow]{outcome.plan.summary}[/yellow]")
        raise typer.Exit(code=3)

    if json_output:
        payload = outcome.model_dump(mode="json")
        payload["exit_code"] = 0
        _emit_json(payload)
        return

    console.print(f"[green]Regeneration status: {outcome.status}[/green]")
    if outcome.committed_artifacts:
        console.print(f"[bold]Committed:[/bold] {', '.join(outcome.committed_artifacts)}")
    console.print(f"[bold]Summary:[/bold]   {outcome.plan.summary}")


@reference_app.command(
    "add",
    help=(
        "Register a local video file or remote URL in the workspace reference library.\n\n"
        "Example:\n"
        '  studio reference add ./sample.mp4 --title "Ocean Pacing" --json'
    ),
)
def reference_add_command(
    source: str = typer.Argument(..., help="Local video file path or http(s) reference URL."),
    title: Optional[str] = typer.Option(None, "--title", help="Human-readable reference title."),
    notes: str = typer.Option("", "--notes", help="Optional user creative notes."),
    rights: str = typer.Option("", "--rights", help="Optional rights/usage notes."),
    json_output: bool = typer.Option(False, "--json", help="Emit ReferenceEntry JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Ingest a local reference video (safely copied) or URL metadata into references/."""
    engine = _build_engine(base_dir)
    try:
        entry = engine.add_reference(source, title=title, notes=notes, rights=rights)
    except ProjectEngineError as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "reference_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(entry.model_dump(mode="json"))
        return

    console.print(f"[green]Registered reference[/green] [bold]{entry.reference_id}[/bold]")
    console.print(f"Title:  {entry.title}")
    console.print(f"Type:   {entry.source_type.value} (status={entry.analysis_status.value})")


@reference_app.command(
    "list",
    help="List all registered references in the workspace library.",
)
def reference_list_command(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON array of references."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """List references and refresh SHA-256 analysis staleness flags."""
    engine = _build_engine(base_dir)
    entries = engine.list_references()
    if json_output:
        _emit_json([e.model_dump(mode="json") for e in entries])
        return
    if not entries:
        console.print("No references registered.")
        return
    table = Table(title="Reference Library", box=box.SIMPLE)
    table.add_column("Reference ID", style="bold cyan", no_wrap=True)
    table.add_column("Title")
    table.add_column("Type")
    table.add_column("Duration")
    table.add_column("Status")
    for e in entries:
        dur = f"{e.duration_seconds:.2f}s" if e.duration_seconds is not None else "-"
        table.add_row(e.reference_id, e.title, e.source_type.value, dur, e.analysis_status.value)
    console.print(table)


@reference_app.command(
    "inspect",
    help="Inspect metadata, checksum, and staleness status for a registered reference.",
)
def reference_inspect_command(
    reference_id: str = typer.Argument(..., help="Target reference ID."),
    json_output: bool = typer.Option(False, "--json", help="Emit ReferenceEntry JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Inspect a reference entry cleanly."""
    engine = _build_engine(base_dir)
    try:
        entry = engine.inspect_reference(reference_id)
    except (ReferenceNotFoundError, ReferenceInspectionError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "reference_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(entry.model_dump(mode="json"))
        return

    console.print(f"[bold]Reference:[/bold] {entry.reference_id} ({entry.title})")
    console.print(f"Status:    {entry.analysis_status.value}")
    console.print(f"Source:    {entry.library_video_path or entry.source_url}")
    console.print(f"SHA-256:   {entry.sha256 or '-'}")


@reference_app.command(
    "analyze",
    help=(
        "Extract frames, contact sheet, scene cuts, and deterministic technical/style analysis "
        "(or optionally reconcile agent observations via --analysis-file).\n\n"
        "Example:\n"
        "  studio reference analyze <reference-id> --max-frames 6 --json"
    ),
)
def reference_analyze_command(
    reference_id: str = typer.Argument(..., help="Target reference ID."),
    max_frames: int = typer.Option(6, "--max-frames", min=1, max=24, help="Representative frames to sample."),
    extract_audio: bool = typer.Option(False, "--extract-audio", help="Extract WAV audio if stream exists."),
    transcript: Optional[Path] = typer.Option(None, "--transcript", help="Optional local transcript file."),
    analysis_file: Optional[Path] = typer.Option(
        None, "--analysis-file", help="Optional JSON overrides from coding-agent inspection."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit ReferenceEntry + ReferenceAnalysisReport JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Analyze a reference video cleanly on CPU without GPU or LLM API requirements."""
    engine = _build_engine(base_dir)
    try:
        entry, report = engine.analyze_reference(
            reference_id,
            max_frames=max_frames,
            extract_audio=extract_audio,
            transcript_file=transcript,
            analysis_file=analysis_file,
        )
    except (ReferenceNotFoundError, ReferenceInspectionError, ProjectEngineError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "reference_analysis_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "entry": entry.model_dump(mode="json"),
                "report": report.model_dump(mode="json"),
            }
        )
        return

    console.print(f"[green]Analyzed reference[/green] {entry.reference_id} (status={entry.analysis_status.value})")
    console.print(f"JSON:     {entry.analysis_json_path}")
    console.print(f"Markdown: {entry.analysis_markdown_path}")


@reference_app.command(
    "report",
    help="Display or emit the structured JSON & Markdown analysis report for a reference.",
)
def reference_report_command(
    reference_id: str = typer.Argument(..., help="Target reference ID."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON report + markdown string."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Retrieve stored analysis report for human or coding-agent inspection."""
    engine = _build_engine(base_dir)
    try:
        entry, report, md_text = engine.report_reference(reference_id)
    except (ReferenceNotFoundError, ReferenceInspectionError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "reference_report_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(
            {
                "entry": entry.model_dump(mode="json"),
                "report": report.model_dump(mode="json"),
                "markdown": md_text,
            }
        )
        return

    console.print(md_text)


@reference_app.command(
    "attach",
    help="Associate a reference video with a creative project without invalidating research.",
)
def reference_attach_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    reference_id: str = typer.Argument(..., help="Reference ID to attach."),
    json_output: bool = typer.Option(False, "--json", help="Emit attachment result JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Associate a reference with a project."""
    engine = _build_engine(base_dir)
    try:
        entry, _ = engine.attach_reference(project_id, reference_id)
    except (ProjectNotFoundError, ReferenceNotFoundError, ReferenceInspectionError, ProjectEngineError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "reference_attach_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json({"project_id": project_id, "reference_id": entry.reference_id, "status": "attached"})
        return

    console.print(f"[green]Attached reference[/green] {entry.reference_id} to project {project_id}.")


@reference_app.command(
    "profile",
    help=(
        "Aggregate one or more analyzed references into a project ReferenceStyleProfile "
        "and selectively invalidate affected downstream artifacts.\n\n"
        "Example:\n"
        "  studio reference profile <project-id> --json"
    ),
)
def reference_profile_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    ref: list[str] = typer.Option([], "--ref", help="Explicit reference IDs (defaults to attached references)."),
    exclude: list[str] = typer.Option([], "--exclude", help="Characteristics excluded by user."),
    pref: list[str] = typer.Option([], "--pref", help="Explicit user preferences."),
    affects_script: bool = typer.Option(
        False,
        "--affects-script",
        help="Also invalidate creative/script.json (default invalidates storyboard & production_plan only).",
    ),
    profile_file: Optional[Path] = typer.Option(
        None, "--profile-file", help="Optional JSON overrides authored by main coding agent."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit ReferenceStyleProfile JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Build creative/reference_profile.json cleanly."""
    engine = _build_engine(base_dir)
    try:
        profile = engine.build_reference_profile(
            project_id,
            reference_ids=ref or None,
            excluded=exclude or None,
            preferences=pref or None,
            profile_file=profile_file,
            affects_script=affects_script,
        )
    except (ProjectNotFoundError, ReferenceNotFoundError, ReferenceInspectionError, ProjectEngineError) as exc:
        if json_output:
            _emit_json({"error": str(exc), "error_type": "reference_profile_error", "exit_code": 1})
        else:
            err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(profile.model_dump(mode="json"))
        return

    console.print(f"[green]Built ReferenceStyleProfile[/green] for {project_id}")
    console.print(f"References: {', '.join(profile.reference_ids)}")
    console.print(f"Pacing:     {profile.desired_pacing}")
    console.print(f"Direction:  {profile.visual_direction}")


def _build_youtube_service(base_dir: Path | None = None) -> YouTubePublishingService:
    paths = StudioPaths.resolve(base_dir=base_dir)
    return YouTubePublishingService(registry=ProjectRegistry(paths.db_path))


def _youtube_error_exit(
    exc: Exception,
    *,
    json_output: bool,
) -> typer.Exit:
    if isinstance(exc, ProjectNotFoundError):
        code, etype = 5, "project_not_found"
    elif isinstance(exc, (PublishingRejectedError, ValueError)):
        code, etype = 2, "publishing_rejected"
    elif isinstance(exc, YouTubeOAuthError):
        code, etype = 3, "youtube_oauth_error"
    elif isinstance(exc, DuplicateUploadPreventedError):
        code, etype = 4, "duplicate_upload_prevented"
    elif isinstance(exc, YouTubeUploadUncertainError):
        code, etype = 6, "youtube_upload_uncertain"
    elif isinstance(exc, (YouTubeAPIError, YouTubePublishingError)):
        code, etype = 1, "youtube_publishing_error"
    else:
        code, etype = 1, "internal_error"

    if json_output:
        _emit_json({"error": str(exc), "error_type": etype, "exit_code": code})
    else:
        err_console.print(f"[red]Error ({etype}):[/red] {exc}")
    return typer.Exit(code=code)


def _require_confirmation(
    *,
    yes: bool,
    json_output: bool,
    prompt_text: str,
) -> None:
    if yes:
        return
    if json_output:
        raise PublishingRejectedError(
            "Sensitive YouTube action requires explicit '--yes' confirmation in JSON mode."
        )
    if not typer.confirm(prompt_text, default=False):
        raise PublishingRejectedError("Action cancelled by user before confirmation.")


# Wording required by YouTube API Services Terms of Service, section 9.1.
YOUTUBE_UPLOAD_NOTICE = (
    "By clicking 'upload,' you certify that the content you are uploading complies with the YouTube Terms "
    "of Service (including the YouTube Community Guidelines) at https://www.youtube.com/t/terms. "
    "Please be sure not to violate others' copyright or privacy rights."
)


def _print_youtube_summary(
    svc: YouTubePublishingService,
    summary: YouTubePrepareSummary,
    *,
    heading: str,
    privacy: str,
) -> None:
    """Show everything an approval or upload covers, unabridged and without markup parsing."""
    ch = summary.target_channel
    try:
        info = probe_video(svc.registry.get_project(summary.project_id).project_dir / summary.video_path)
        media = f"{info.width}x{info.height}, {info.duration_seconds:.2f}s, {info.fps:.2f} fps"
    except VideoProbeError as exc:
        media = f"unavailable ({exc})"
    meta = summary.metadata
    console.print(f"[bold]{heading}[/bold]")
    for label, value in (
        ("Project", f"{summary.project_id} ({summary.lifecycle_status}, qa_passed={summary.qa_passed})"),
        ("Channel", ch.title if ch else "NOT CONNECTED (upload will require re-approval)"),
        ("Channel ID", ch.channel_id if ch else "-"),
        ("Video", summary.video_path),
        ("SHA-256", summary.video_checksum),
        ("Media", media),
        ("Title", meta.title),
        ("Description", meta.description),
        ("Tags", ", ".join(meta.tags) or "(none)"),
        ("Category", meta.category_id),
        ("Kids", "made for kids" if meta.made_for_kids else "not made for kids"),
        ("Thumbnail", meta.thumbnail_path or "(none)"),
        ("Playlist", meta.playlist_id or "(none)"),
        ("Privacy", privacy.upper()),
        ("Approvals", f"final_video={summary.final_video_approved}, metadata={summary.metadata_approved}"),
    ):
        console.print(f"{label + ':':<13}{value}", markup=False, highlight=False, soft_wrap=True)


@youtube_app.command(
    "connect",
    help="Connect a Google/YouTube account via local OAuth 2.0 loopback PKCE flow.",
)
def youtube_connect_command(
    client_secrets: Optional[Path] = typer.Option(
        None,
        "--client-secrets",
        help="Path to Google Cloud Desktop/Installed OAuth client_secret.json.",
    ),
    no_browser: bool = typer.Option(
        False, "--no-browser", help="Print OAuth consent URL instead of launching browser."
    ),
    timeout: int = typer.Option(180, "--timeout", min=15, max=600, help="OAuth callback timeout in seconds."),
    json_output: bool = typer.Option(False, "--json", help="Emit non-sensitive connection status JSON."),
) -> None:
    """Run local OAuth authorization and save user credentials outside project directories."""
    oauth = YouTubeOAuthManager()
    try:
        status = oauth.connect(
            client_secrets_path=client_secrets,
            open_browser=not no_browser,
            timeout_seconds=timeout,
            prompt_url_callback=(
                None
                if json_output
                else lambda url: console.print(f"Authorize in browser:\n[cyan]{url}[/cyan]")
            ),
        )
    except YouTubeOAuthError as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(status.model_dump(mode="json"))
        return

    ch_desc = (
        f"{status.channel.title} ({status.channel.channel_id})"
        if status.channel
        else "authenticated account"
    )
    console.print(f"[green]Connected YouTube account:[/green] {ch_desc}")
    console.print(f"Credentials file: {status.credentials_file}")
    console.print(f"Scopes:           {', '.join(status.scopes)}")


@youtube_app.command(
    "status",
    help="Inspect connected YouTube OAuth account, target channel, and credential readiness.",
)
def youtube_status_command(
    client_secrets: Optional[Path] = typer.Option(None, "--client-secrets", help="Optional client_secret.json path."),
    verify_live: bool = typer.Option(
        False, "--verify-live", help="Refresh token if expired and query live YouTube channel identity."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit status JSON."),
) -> None:
    """Show connected YouTube OAuth status cleanly without exposing tokens or secrets."""
    oauth = YouTubeOAuthManager()
    st = oauth.status(client_secrets_path=client_secrets, verify_live=verify_live)
    if json_output:
        _emit_json(st.model_dump(mode="json"))
        return

    console.print(f"[bold]Connected:[/bold] {'yes' if st.connected else 'no'}")
    console.print(f"[bold]Client secrets:[/bold] {st.client_secrets_path or 'not found'}")
    console.print(f"[bold]Credentials file:[/bold] {st.credentials_file}")
    if st.channel:
        console.print(f"[bold]Target channel:[/bold] {st.channel.title} ({st.channel.channel_id})")
    if st.scopes:
        console.print(f"[bold]Scopes:[/bold] {', '.join(st.scopes)}")
    if st.token_expires_at:
        console.print(
            f"[bold]Token expires:[/bold] {st.token_expires_at.isoformat()} "
            f"(needs_refresh={st.needs_refresh})"
        )
    if st.error:
        err_console.print(f"[yellow]Note:[/yellow] {st.error}")


@youtube_app.command(
    "disconnect",
    help="Revoke (best effort) and delete locally stored YouTube OAuth credentials.",
)
def youtube_disconnect_command(
    no_revoke: bool = typer.Option(False, "--no-revoke", help="Delete local credentials without calling Google revoke."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm disconnecting stored YouTube credentials."),
    json_output: bool = typer.Option(False, "--json", help="Emit disconnect result JSON."),
) -> None:
    """Remove local YouTube credentials cleanly."""
    try:
        _require_confirmation(
            yes=yes,
            json_output=json_output,
            prompt_text="Remove locally stored YouTube OAuth credentials?",
        )
    except PublishingRejectedError as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    result = YouTubeOAuthManager().disconnect(revoke_remote=not no_revoke)
    if json_output:
        _emit_json(result)
        return

    console.print("[green]Disconnected YouTube account.[/green]")
    console.print(f"Removed local credentials: {result['removed_local_credentials']}")
    console.print(f"Remote token revoked:      {result['remote_token_revoked']}")


@youtube_app.command(
    "prepare",
    help="Prepare/validate project YouTube metadata, render checksum, thumbnail, and approval readiness.",
)
def youtube_prepare_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    render_version: Optional[str] = typer.Option(None, "--render-version", help="Specific final_<ver>.mp4 tag."),
    title: Optional[str] = typer.Option(None, "--title", help="Set YouTube video title."),
    description: Optional[str] = typer.Option(None, "--description", help="Set YouTube video description."),
    tag: list[str] = typer.Option([], "--tag", help="Replace tags list (repeat --tag)."),
    category_id: Optional[str] = typer.Option(None, "--category-id", help="YouTube category ID (default 27)."),
    thumbnail: Optional[str] = typer.Option(None, "--thumbnail", help="Project-relative JPEG/PNG thumbnail path."),
    playlist_id: Optional[str] = typer.Option(None, "--playlist-id", help="Optional YouTube playlist ID."),
    made_for_kids: Optional[bool] = typer.Option(None, "--made-for-kids/--not-for-kids", help="Declared COPPA flag."),
    json_output: bool = typer.Option(False, "--json", help="Emit preparation summary JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Prepare upload metadata without approving or uploading."""
    svc = _build_youtube_service(base_dir)
    try:
        summary = svc.prepare(
            project_id,
            render_version=render_version,
            title=title,
            description=description,
            tags=tag or None,
            category_id=category_id,
            thumbnail_path=thumbnail,
            playlist_id=playlist_id,
            made_for_kids=made_for_kids,
        )
    except (ProjectNotFoundError, YouTubePublishingError, ValueError) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(summary.model_dump(mode="json"))
        return

    ch = f"{summary.target_channel.title} ({summary.target_channel.channel_id})" if summary.target_channel else "not connected"
    console.print(f"[bold]Prepared YouTube package:[/bold] {summary.project_id}")
    console.print(f"Lifecycle:      {summary.lifecycle_status} (qa_passed={summary.qa_passed})")
    console.print(f"Target channel: {ch}")
    console.print(f"Video:          {summary.video_path} (sha256={summary.video_checksum[:12]}...)")
    console.print(f"Title:          {summary.metadata.title}")
    console.print(f"Privacy:        {summary.metadata.visibility.value}")
    console.print(
        f"Approvals:      final_video={summary.final_video_approved}, metadata={summary.metadata_approved}"
    )
    if summary.thumbnail_validation:
        console.print(
            f"Thumbnail:      {summary.thumbnail_validation.path} (valid={summary.thumbnail_validation.valid})"
        )
    for warn in summary.warnings:
        console.print(f"[yellow]Warning:[/yellow] {warn}")


@youtube_app.command(
    "metadata",
    help="Inspect or edit YouTube metadata cleanly (automatically invalidates stale metadata approvals).",
)
def youtube_metadata_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    title: Optional[str] = typer.Option(None, "--title", help="Update video title."),
    description: Optional[str] = typer.Option(None, "--description", help="Update video description."),
    tag: list[str] = typer.Option([], "--tag", help="Replace tags list (repeat --tag)."),
    category_id: Optional[str] = typer.Option(None, "--category-id", help="Update category ID."),
    thumbnail: Optional[str] = typer.Option(None, "--thumbnail", help="Set project-relative thumbnail path."),
    playlist_id: Optional[str] = typer.Option(None, "--playlist-id", help="Set playlist ID."),
    clear_thumbnail: bool = typer.Option(False, "--clear-thumbnail", help="Remove thumbnail setting."),
    clear_playlist: bool = typer.Option(False, "--clear-playlist", help="Remove playlist setting."),
    json_output: bool = typer.Option(False, "--json", help="Emit metadata JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Inspect or edit publishing/metadata.json."""
    svc = _build_youtube_service(base_dir)
    editing = any(
        [
            title is not None,
            description is not None,
            bool(tag),
            category_id is not None,
            thumbnail is not None,
            playlist_id is not None,
            clear_thumbnail,
            clear_playlist,
        ]
    )
    try:
        if editing:
            summary = svc.update_metadata(
                project_id,
                title=title,
                description=description,
                tags=tag or None,
                category_id=category_id,
                thumbnail_path=thumbnail,
                playlist_id=playlist_id,
                clear_thumbnail=clear_thumbnail,
                clear_playlist=clear_playlist,
            )
            payload = {
                "project_id": project_id,
                "metadata": summary.metadata.model_dump(mode="json"),
                "metadata_checksum": summary.metadata_checksum,
                "metadata_approved": summary.metadata_approved,
            }
        else:
            meta, meta_sha = svc.get_metadata(project_id)
            payload = {
                "project_id": project_id,
                "metadata": meta.model_dump(mode="json"),
                "metadata_checksum": meta_sha,
            }
    except (ProjectNotFoundError, YouTubePublishingError, ValueError) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(payload)
        return

    meta_obj = payload["metadata"]
    console.print(f"[bold]YouTube Metadata[/bold] ({project_id}, sha256={payload['metadata_checksum'][:12]}...)")
    console.print(f"Title:       {meta_obj['title']}")
    console.print(f"Description: {meta_obj['description']}")
    console.print(f"Tags:        {', '.join(meta_obj['tags']) or '(none)'}")
    console.print(f"Category:    {meta_obj['category_id']}")
    console.print(f"Visibility:  {meta_obj['visibility']}")
    console.print(f"Thumbnail:   {meta_obj['thumbnail_path'] or '(none)'}")
    console.print(f"Playlist:    {meta_obj['playlist_id'] or '(none)'}")


@youtube_app.command(
    "approve",
    help="Record explicit human approval for private upload OR separate public/unlisted/scheduled release.",
)
def youtube_approve_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    visibility: YouTubeVisibility = typer.Option(
        YouTubeVisibility.PRIVATE,
        "--visibility",
        help="Approve private upload (default) or separate public/unlisted release.",
    ),
    schedule_at: Optional[str] = typer.Option(
        None, "--schedule", help="Optional ISO-8601 timestamp with timezone to approve scheduling."
    ),
    render_version: Optional[str] = typer.Option(None, "--render-version", help="Specific final_<ver>.mp4 tag."),
    approved_by: str = typer.Option("human_reviewer", "--approved-by", help="Reviewer name recorded in audit ledger."),
    notes: Optional[str] = typer.Option(None, "--notes", help="Optional approval notes."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm approval explicitly."),
    json_output: bool = typer.Option(False, "--json", help="Emit approval JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Display exact target video/metadata/channel and record explicit SHA-256-bound approval."""
    svc = _build_youtube_service(base_dir)
    try:
        summary = svc.prepare(project_id, render_version=render_version)
        if not json_output:
            _print_youtube_summary(
                svc, summary, heading="Approval Preview", privacy=visibility.value
            )
            console.print(f"Target action: visibility={visibility.value}" + (f", schedule={schedule_at}" if schedule_at else ""))

        _require_confirmation(
            yes=yes,
            json_output=json_output,
            prompt_text=f"Record explicit approval by '{approved_by}' for {project_id} ({visibility.value})?",
        )

        if schedule_at is not None:
            parsed_ts = datetime.fromisoformat(schedule_at)
            rec = svc.approve_schedule(
                project_id,
                publish_at=parsed_ts,
                approved_by=approved_by,
                notes=notes,
            )
            result = {"project_id": project_id, "approval": rec.model_dump(mode="json")}
        elif visibility in {YouTubeVisibility.PUBLIC, YouTubeVisibility.UNLISTED}:
            rec = svc.approve_publication(
                project_id,
                visibility=visibility,
                approved_by=approved_by,
                notes=notes,
            )
            result = {"project_id": project_id, "approval": rec.model_dump(mode="json")}
        else:
            vid_rec, meta_rec = svc.approve_upload(
                project_id,
                approved_by=approved_by,
                notes=notes,
                render_version=render_version,
            )
            result = {
                "project_id": project_id,
                "final_video_approval": vid_rec.model_dump(mode="json"),
                "metadata_approval": meta_rec.model_dump(mode="json"),
            }
    except (
        ProjectNotFoundError,
        PublishingRejectedError,
        YouTubePublishingError,
        ValueError,
    ) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(result)
        return
    console.print(f"[green]Recorded explicit approval[/green] for {project_id}.")


@youtube_app.command(
    "upload",
    help="Upload an approved, QA-passed video to YouTube using resumable upload (defaults to private).",
)
def youtube_upload_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    privacy: YouTubeVisibility = typer.Option(
        YouTubeVisibility.PRIVATE,
        "--privacy",
        help="Upload privacy status (strictly defaults to private).",
    ),
    render_version: Optional[str] = typer.Option(None, "--render-version", help="Specific final_<ver>.mp4 tag."),
    resume: bool = typer.Option(True, "--resume/--no-resume", help="Probe/resume interrupted sessions cleanly."),
    force_new: bool = typer.Option(False, "--force-new", help="Allow uploading even if same checksum already exists."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm uploading to YouTube explicitly."),
    json_output: bool = typer.Option(False, "--json", help="Emit YouTubePublishRecord JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Upload approved render privately (or with separate release approval)."""
    svc = _build_youtube_service(base_dir)
    try:
        summary = svc.prepare(project_id, render_version=render_version)
        if not json_output:
            _print_youtube_summary(
                svc, summary, heading="Upload Confirmation Summary", privacy=privacy.value
            )
        err_console.print(YOUTUBE_UPLOAD_NOTICE, markup=False, highlight=False, soft_wrap=True)
        _require_confirmation(
            yes=yes,
            json_output=json_output,
            prompt_text=f"Upload '{summary.video_path}' to YouTube ({privacy.value})?",
        )
        record = svc.upload(
            project_id,
            privacy=privacy,
            render_version=render_version,
            resume=resume,
            force_new=force_new,
        )
    except (
        ProjectNotFoundError,
        PublishingRejectedError,
        YouTubeOAuthError,
        DuplicateUploadPreventedError,
        YouTubeUploadUncertainError,
        YouTubeAPIError,
        YouTubePublishingError,
    ) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(record.model_dump(mode="json"))
        return

    console.print(f"[green]YouTube upload {record.upload_state.value}:[/green] {record.youtube_url}")
    console.print(f"Attempt ID: {record.attempt_id}")
    console.print(f"Privacy:    {record.privacy_status.value}")
    if record.error_message:
        err_console.print(f"[red]{record.error_message}[/red]")
    if record.thumbnail_note:
        console.print(f"Thumbnail:  {record.thumbnail_note}")


@youtube_app.command(
    "thumbnail",
    help="Apply the approved custom thumbnail after YouTube finishes processing the uploaded video.",
)
def youtube_thumbnail_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    attempt_id: Optional[str] = typer.Option(None, "--attempt-id", help="Specific publishing attempt ID."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm setting the thumbnail explicitly."),
    json_output: bool = typer.Option(False, "--json", help="Emit updated YouTubePublishRecord JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Set the thumbnail chosen in the approved metadata; privacy is never touched."""
    svc = _build_youtube_service(base_dir)
    try:
        _require_confirmation(
            yes=yes,
            json_output=json_output,
            prompt_text=f"Set the approved custom thumbnail on YouTube for {project_id}?",
        )
        record = svc.apply_thumbnail(project_id, attempt_id=attempt_id)
    except (
        ProjectNotFoundError,
        PublishingRejectedError,
        YouTubeOAuthError,
        YouTubeAPIError,
        YouTubePublishingError,
    ) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(record.model_dump(mode="json"))
        return
    console.print(f"Thumbnail applied: {record.thumbnail_applied} — {record.thumbnail_note}")


@youtube_app.command(
    "verify",
    help="Fetch uploaded video from YouTube Data API v3 and verify metadata & privacy state.",
)
def youtube_verify_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    attempt_id: Optional[str] = typer.Option(None, "--attempt-id", help="Specific publishing attempt ID."),
    json_output: bool = typer.Option(False, "--json", help="Emit YouTubeVerificationResult JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Verify uploaded video against intended metadata."""
    svc = _build_youtube_service(base_dir)
    try:
        res = svc.verify(project_id, attempt_id=attempt_id)
    except (
        ProjectNotFoundError,
        YouTubeOAuthError,
        YouTubeAPIError,
        YouTubePublishingError,
    ) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(res.model_dump(mode="json"))
        return

    console.print(f"[bold]Verification:[/bold] {res.verification_state.value} (upload_state={res.upload_state.value})")
    console.print(f"YouTube URL: {res.youtube_url}")
    console.print(f"Channel ID:  {res.actual_channel_id or 'unknown'}")
    console.print(f"Upload:      {res.remote_upload_status or 'unknown'}")
    console.print(f"Processing:  {res.processing_status}")
    if res.failure_reason:
        err_console.print(f"[red]Failure reason:[/red] {res.failure_reason}")
    console.print(f"Privacy:     {res.actual_privacy_status.value if res.actual_privacy_status else 'unknown'}")
    for mismatch in res.mismatches:
        err_console.print(f"[red]Mismatch:[/red] {mismatch}")


@youtube_app.command(
    "history",
    help="Display persistent publishing history for a project across renders and attempts.",
)
def youtube_history_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    json_output: bool = typer.Option(False, "--json", help="Emit publishing history JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """List persistent YouTube publishing attempts cleanly."""
    svc = _build_youtube_service(base_dir)
    try:
        attempts = svc.list_history(project_id)
    except (ProjectNotFoundError, YouTubePublishingError) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json({"project_id": project_id, "attempts": [a.model_dump(mode="json") for a in attempts]})
        return

    if not attempts:
        console.print(f"No YouTube publishing attempts recorded for {project_id}.")
        return

    table = Table(title=f"YouTube Publishing History — {project_id}", box=box.ROUNDED)
    table.add_column("Attempt", style="cyan")
    table.add_column("Render")
    table.add_column("Video ID")
    table.add_column("State")
    table.add_column("Verify")
    table.add_column("Privacy")
    table.add_column("Retries", justify="right")
    for att in attempts:
        table.add_row(
            att.attempt_id,
            att.render_version,
            att.youtube_video_id or "-",
            att.upload_state.value,
            att.verification_state.value,
            att.privacy_status.value,
            str(att.retry_count),
        )
    console.print(table)


@youtube_app.command(
    "publish",
    help="Change an uploaded private video to explicit public or unlisted visibility after separate approval.",
)
def youtube_publish_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    privacy: YouTubeVisibility = typer.Option(
        ...,
        "--privacy",
        help="Target visibility ('public' or 'unlisted').",
    ),
    attempt_id: Optional[str] = typer.Option(None, "--attempt-id", help="Specific publishing attempt ID."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm visibility publication explicitly."),
    json_output: bool = typer.Option(False, "--json", help="Emit updated YouTubePublishRecord JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Publish an already-uploaded private video with separate explicit human approval."""
    svc = _build_youtube_service(base_dir)
    try:
        latest = svc.get_latest_attempt(project_id, attempt_id=attempt_id)
        if not json_output and latest is not None:
            console.print(
                f"Target: video={latest.youtube_video_id} channel={latest.channel_title or latest.channel_id} "
                f"title={latest.metadata_snapshot.title!r} -> privacy={privacy.value}"
            )
        _require_confirmation(
            yes=yes,
            json_output=json_output,
            prompt_text=f"Change YouTube video visibility for {project_id} to '{privacy.value}'?",
        )
        updated = svc.publish_visibility(
            project_id, visibility=privacy, attempt_id=attempt_id
        )
    except (
        ProjectNotFoundError,
        PublishingRejectedError,
        YouTubeOAuthError,
        YouTubeAPIError,
        YouTubePublishingError,
    ) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(updated.model_dump(mode="json"))
        return
    console.print(
        f"[green]Updated visibility to {updated.privacy_status.value}:[/green] {updated.youtube_url} "
        f"(verification={updated.verification_state.value})"
    )


@youtube_app.command(
    "schedule",
    help="Schedule an uploaded private video for future publication after separate explicit approval.",
)
def youtube_schedule_command(
    project_id: str = typer.Argument(..., help="Target project ID."),
    at: str = typer.Option(..., "--at", help="ISO-8601 publication timestamp WITH timezone (e.g. 2027-01-15T18:00:00Z)."),
    attempt_id: Optional[str] = typer.Option(None, "--attempt-id", help="Specific publishing attempt ID."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm scheduled publication explicitly."),
    json_output: bool = typer.Option(False, "--json", help="Emit updated YouTubePublishRecord JSON."),
    base_dir: Optional[Path] = typer.Option(None, "--base-dir", help="Override workspace root."),
) -> None:
    """Schedule a private YouTube video using explicit human approval."""
    svc = _build_youtube_service(base_dir)
    try:
        parsed_ts = datetime.fromisoformat(at)
        latest = svc.get_latest_attempt(project_id, attempt_id=attempt_id)
        if not json_output and latest is not None:
            console.print(
                f"Target: video={latest.youtube_video_id} channel={latest.channel_title or latest.channel_id} "
                f"schedule_at={at}"
            )
        _require_confirmation(
            yes=yes,
            json_output=json_output,
            prompt_text=f"Schedule YouTube video for {project_id} at '{at}'?",
        )
        updated = svc.schedule_publication(
            project_id, publish_at=parsed_ts, attempt_id=attempt_id
        )
    except (
        ProjectNotFoundError,
        PublishingRejectedError,
        YouTubeOAuthError,
        YouTubeAPIError,
        YouTubePublishingError,
        ValueError,
    ) as exc:
        raise _youtube_error_exit(exc, json_output=json_output) from exc

    if json_output:
        _emit_json(updated.model_dump(mode="json"))
        return
    console.print(
        f"[green]Scheduled YouTube video[/green] {updated.youtube_url} for {updated.scheduled_publish_at} "
        f"(privacy={updated.privacy_status.value}, verification={updated.verification_state.value})"
    )


if __name__ == "__main__":
    app()
