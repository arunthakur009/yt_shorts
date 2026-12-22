"""Typer CLI for Beyond the Unknown Studio (Stage 1 Foundation)."""

from __future__ import annotations

import importlib.metadata
import os
import shutil
import sqlite3
import sys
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
    resolve_tts_provider,
    setup_kokoro_models,
)
from studio.config import PRODUCT_NAME, StudioPaths
from studio.project import ProjectEngine, ProjectEngineError
from studio.registry import ProjectNotFoundError, ProjectRegistry
from studio.rendering import detect_hyperframes_runtime
from studio.schemas import LifecycleStage, VisualStyle

app = typer.Typer(
    name="studio",
    no_args_is_help=True,
    help=(
        f"{PRODUCT_NAME} — prompt-driven, code-first YouTube Shorts project engine.\n\n"
        "Examples:\n"
        '  studio create "Create a cinematic Short about the Mary Celeste mystery"\n'
        "  studio create --prompt-file idea.md\n"
        "  studio list\n"
        "  studio show <project-id>\n"
        "  studio validate <project-id>\n"
        "  studio status <project-id>\n"
        "  studio audio doctor\n"
        "  studio audio generate <project-id> --script-file narration.json\n"
        "  studio render <project-id> --preview\n"
        "  studio inspect-render <project-id>\n"
        "  studio doctor"
    ),
)

audio_app = typer.Typer(
    name="audio",
    no_args_is_help=True,
    help=(
        "Audio & narration production commands (TTS, subtitles, music/SFX mixing, QA).\n\n"
        "Examples:\n"
        "  studio audio doctor\n"
        "  studio audio voices --provider edge_tts\n"
        "  studio audio generate <project-id> --script-file narration.json\n"
        "  studio audio mix <project-id>\n"
        "  studio audio inspect <project-id>"
    ),
)
app.add_typer(audio_app, name="audio")

console = Console()
err_console = Console(stderr=True)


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
    help=(
        "Create a new YouTube Shorts project from a prompt or prompt file.\n\n"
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
        min=30,
        max=60,
        help="Target duration in seconds (30-60).",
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
) -> None:
    """Display all projects registered in SQLite."""
    engine = _build_engine(base_dir)
    records = engine.list_projects(status=status)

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
) -> None:
    """Inspect a project's full details."""
    engine = _build_engine(base_dir)
    try:
        details = engine.show_project(project_id)
    except ProjectNotFoundError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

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
) -> None:
    """Run integrity and schema checks on a project."""
    engine = _build_engine(base_dir)
    result = engine.validate_project(project_id)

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
) -> None:
    """Show lifecycle stage progress for a project."""
    engine = _build_engine(base_dir)
    try:
        report = engine.status_project(project_id)
    except ProjectNotFoundError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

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
    help=(
        "Check Python, dependencies, FFmpeg (optional in Stage 1), permissions, and SQLite.\n\n"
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
) -> None:
    """Validate runtime environment prerequisites for Stage 1."""
    paths = StudioPaths.resolve(base_dir=base_dir)
    failures: list[str] = []

    table = Table(title=f"{PRODUCT_NAME} — Environment Doctor")
    table.add_column("Check", style="bold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Details")

    # 1. Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        table.add_row("Python", "[green]OK[/green]", f"Python {py_ver} ({sys.executable})")
    else:
        table.add_row("Python", "[red]FAIL[/red]", f"Python {py_ver} (< 3.11 required)")
        failures.append("Python >= 3.11 is required.")

    # 2. Required packages
    for pkg_name in ("typer", "pydantic", "PyYAML", "Pillow"):
        try:
            pkg_ver = importlib.metadata.version(pkg_name)
            table.add_row(f"Package: {pkg_name}", "[green]OK[/green]", f"v{pkg_ver}")
        except importlib.metadata.PackageNotFoundError:
            table.add_row(f"Package: {pkg_name}", "[red]FAIL[/red]", "Not installed")
            failures.append(f"Missing required package: {pkg_name}")

    # 3. FFmpeg / FFprobe / Node.js rendering runtime
    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        table.add_row("FFmpeg", "[green]OK[/green]", ffmpeg_path)
    else:
        table.add_row("FFmpeg", "[yellow]WARN[/yellow]", "Not found on PATH (required for rendering).")

    ffprobe_path = shutil.which("ffprobe")
    if ffprobe_path:
        table.add_row("FFprobe", "[green]OK[/green]", ffprobe_path)
    else:
        table.add_row("FFprobe", "[yellow]WARN[/yellow]", "Not found on PATH (required for render QA).")

    node_path = shutil.which("node")
    three_dir = Path(__file__).resolve().parent / "rendering" / "node" / "node_modules" / "three"
    if node_path and three_dir.is_dir():
        table.add_row("Node / Three.js", "[green]OK[/green]", f"{node_path} (Three.js installed)")
    elif node_path:
        table.add_row(
            "Node / Three.js",
            "[yellow]WARN[/yellow]",
            f"{node_path} found, but Three.js node_modules missing under rendering/node/",
        )
    else:
        table.add_row(
            "Node / Three.js",
            "[yellow]WARN[/yellow]",
            "Node.js not found (optional unless rendering 'three_scene').",
        )

    hf_info = detect_hyperframes_runtime()
    if hf_info.available:
        browser_note = (
            f", browser={hf_info.chromium_path}"
            if hf_info.chromium_path
            else ", browser=not cached (set HYPERFRAMES_BROWSER_PATH)"
        )
        table.add_row(
            "HyperFrames",
            "[green]OK[/green]",
            f"v{hf_info.version or 'unknown'} ({hf_info.executable}{browser_note})",
        )
    else:
        table.add_row(
            "HyperFrames",
            "[yellow]WARN[/yellow]",
            hf_info.error or "HyperFrames CLI not installed.",
        )

    # 4. Project & state directory permissions
    try:
        paths.ensure_runtime_dirs()
        projects_ok = os.access(paths.projects_dir, os.R_OK | os.W_OK | os.X_OK)
        state_ok = os.access(paths.state_dir, os.R_OK | os.W_OK | os.X_OK)
        if projects_ok and state_ok:
            table.add_row(
                "Workspace Permissions",
                "[green]OK[/green]",
                f"projects={paths.projects_dir}, state={paths.state_dir}",
            )
        else:
            table.add_row(
                "Workspace Permissions",
                "[red]FAIL[/red]",
                f"Insufficient RWX permissions on {paths.projects_dir} or {paths.state_dir}",
            )
            failures.append("Insufficient directory permissions for projects/ or state/.")
    except OSError as exc:
        table.add_row("Workspace Permissions", "[red]FAIL[/red]", str(exc))
        failures.append(f"Directory permission check failed: {exc}")

    # 5. SQLite availability & registry initialization
    try:
        registry = ProjectRegistry(paths.db_path)
        schema_ver = registry.get_schema_version()
        table.add_row(
            "SQLite Registry",
            "[green]OK[/green]",
            f"sqlite3 v{sqlite3.sqlite_version}, db={paths.db_path}, schema v{schema_ver}",
        )
    except Exception as exc:
        table.add_row("SQLite Registry", "[red]FAIL[/red]", str(exc))
        failures.append(f"SQLite registry check failed: {exc}")

    console.print(table)
    if failures:
        raise typer.Exit(code=1)


@app.command(
    "render",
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
    """Inspect Stage 3 audio runtime readiness."""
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


if __name__ == "__main__":
    app()
