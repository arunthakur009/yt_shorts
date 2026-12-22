"""Core project creation, inspection, validation, and status engine."""

from __future__ import annotations

import json
import re
import shutil
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from studio.audio import (
    AUDIO_MANIFEST_FILENAME,
    AUDIO_QA_REPORT_FILENAME,
    FINAL_AUDIO_MIX_FILENAME,
    NARRATION_SCRIPT_FILENAME,
    AudioEngine,
    AudioError,
    AudioMixOutcome,
    AudioProjectManifest,
    AudioQualityReport,
    NarrationGenerationOutcome,
    SubtitleMode,
    TTSProviderType,
)
from studio.config import (
    APPROVAL_LEDGER_FILENAME,
    ASSET_MANIFEST_FILENAME,
    CONFIG_VERSION,
    ORIGINAL_PROMPT_FILENAME,
    PROJECT_CONFIG_FILENAME,
    PROJECT_MANIFEST_FILENAME,
    PROJECT_REQUIRED_DIRS,
    QUALITY_REPORT_FILENAME,
    SCHEMA_VERSION,
    StudioPaths,
)
from studio.intelligence import (
    BRIEF_JSON_REL,
    GENERATION_META_REL,
    REFERENCE_PROFILE_JSON_REL,
    ArtifactAuthoringContract,
    ArtifactName,
    CreativeBriefSpec,
    CreativeInspectionBundle,
    CreativeIntelligenceEngine,
    CreativePipelineResult,
    CreativeStoryboardPlan,
    GenerationMetadata,
    IntelligenceLLMProvider,
    LLMConfig,
    LLMProviderError,
    OpenRouterProvider,
    RegenerationCoordinator,
    RegenerationOutcome,
    RegenerationPlan,
    ResearchProviderError,
    ResearchReport,
    ResearchSearchProvider,
    ResearchSource,
    ScriptDurationExceededError,
    ScriptPlan,
    StoryboardPlanningError,
    ValidationFailureError,
    WordBudget,
    resolve_search_provider,
)
from studio.lifecycle import LifecycleManager
from studio.publishing.approvals import ApprovalManager, compute_sha256
from studio.quality import (
    QualityAuditor,
    QualityAuditRequest,
    VideoProbeError,
    VideoProbeInfo,
    VideoQualityAuditor,
    probe_video,
)
from studio.references import (
    ReferenceAnalysisReport,
    ReferenceEntry,
    ReferenceInspectionError,
    ReferenceLibrary,
    ReferenceStyleProfile,
)
from studio.registry import ProjectRecord, ProjectRegistry
from studio.rendering import (
    SUPPORTED_RENDERERS,
    AssetResolutionError,
    AssetResolver,
    FFmpegComposer,
    Renderer,
    RenderError,
    RenderRequest,
    RenderResult,
    TimelineCalculator,
    TimelineError,
    resolve_renderer,
)
from studio.schemas import (
    PIPELINE_STAGES,
    ApprovalLedger,
    ApprovalStage,
    AssetManifest,
    AssetType,
    CreativeConfig,
    LifecycleStage,
    ProductionStatus,
    ProjectConfig,
    ProjectFormat,
    ProjectManifest,
    ProjectMeta,
    QualityReport,
    StageHistoryEntry,
    Storyboard,
    VideoConfig,
    VisualStyle,
    utc_now,
)


class ProjectEngineError(Exception):
    """Base error for project operations."""


class ProjectValidationResult:
    """Structured outcome of validating a project's files, schemas, and state."""

    def __init__(
        self,
        *,
        project_id: str,
        errors: list[str] | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        self.project_id = project_id
        self.errors: list[str] = errors or []
        self.warnings: list[str] = warnings or []

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


@dataclass(frozen=True)
class ProjectDetails:
    """Full inspection bundle returned for `studio show`."""

    record: ProjectRecord
    config: ProjectConfig
    manifest: ProjectManifest
    artifacts: list[Path]
    approvals: ApprovalLedger


@dataclass(frozen=True)
class ProjectStatusReport:
    """Lifecycle progress bundle returned for `studio status`."""

    project_id: str
    title: str
    current_stage: LifecycleStage
    failed_stage: LifecycleStage | None
    completed_stages: list[LifecycleStage]
    remaining_stages: list[LifecycleStage]
    stage_history: list[StageHistoryEntry]


@dataclass(frozen=True)
class RenderOutcome:
    """Result returned by ProjectEngine.render_project."""

    project_id: str
    render_result: RenderResult
    qa_report: QualityReport | None
    lifecycle_status: LifecycleStage
    invalidated_approvals: list[str]


@dataclass(frozen=True)
class RenderInspection:
    """Inspection summary returned by ProjectEngine.inspect_render."""

    project_id: str
    config: ProjectConfig
    manifest: ProjectManifest
    render_files: list[Path]
    active_video: Path | None
    probe_info: VideoProbeInfo | None
    probe_error: str | None
    qa_report: QualityReport | None


def derive_title_from_prompt(prompt: str) -> str:
    """Generate a concise human-readable title from a natural-language prompt."""
    first_line = next(
        (line.strip() for line in prompt.splitlines() if line.strip()),
        "Untitled Short",
    )
    cleaned = re.sub(r"^#+\s*", "", first_line).strip()
    cleaned = re.sub(
        r"^(?:create|make|generate|produce|build)\s+(?:a|an)\s+"
        r"(?:cinematic|documentary|educational|youtube)?\s*(?:short|video)?\s*"
        r"(?:about|on|explaining|exploring)?\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    candidate = cleaned or first_line
    if len(candidate) > 80:
        candidate = candidate[:77].rstrip() + "..."
    return candidate[:1].upper() + candidate[1:] if candidate else "Untitled Short"


def slugify_for_id(text: str, *, max_length: int = 20) -> str:
    """Convert arbitrary text into a safe lowercase hyphenated slug."""
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    lowered = normalized.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) > max_length:
        cut = slug[:max_length]
        if "-" in cut and not slug[max_length : max_length + 1] == "-":
            word_cut = cut.rsplit("-", 1)[0]
            if len(word_cut) >= 3:
                cut = word_cut
        slug = cut.rstrip("-")
    if len(slug) < 3:
        slug = f"short-{slug}".strip("-")
    if len(slug) < 3:
        slug = "short-project"
    return slug


class ProjectEngine:
    """Agent-independent engine managing project lifecycle, files, and SQLite registry."""

    def __init__(
        self,
        *,
        paths: StudioPaths | None = None,
        registry: ProjectRegistry | None = None,
    ) -> None:
        self.paths = paths or StudioPaths.resolve()
        self.registry = registry or ProjectRegistry(self.paths.db_path)
        self.approval_manager = ApprovalManager()
        self.lifecycle = LifecycleManager(
            registry=self.registry,
            approval_manager=self.approval_manager,
        )
        self.audio_engine = AudioEngine()
        self.reference_library = ReferenceLibrary(references_dir=self.paths.references_dir)

    def _generate_unique_project_id(self, title: str) -> str:
        base_slug = slugify_for_id(title)
        for _ in range(32):
            suffix = uuid.uuid4().hex[:6]
            candidate = f"{base_slug}-{suffix}"
            if (
                not self.registry.project_exists(candidate)
                and not (self.paths.projects_dir / candidate).exists()
            ):
                return candidate
        raise ProjectEngineError("Unable to allocate a unique project ID after retries.")

    def _load_template(self, template_name: str | None) -> dict[str, Any]:
        if template_name is None:
            return {}
        template_file = self.paths.templates_dir / "shorts" / f"{template_name}.yaml"
        if not template_file.is_file():
            raise ProjectEngineError(
                f"Template '{template_name}' not found at {template_file}."
            )
        loaded = yaml.safe_load(template_file.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ProjectEngineError(f"Template '{template_name}' must be a YAML mapping.")
        return loaded

    def create_project(
        self,
        prompt: str,
        *,
        title: str | None = None,
        template: str | None = "cinematic",
        visual_style: VisualStyle | None = None,
        target_duration: int | None = None,
        renderer: str | None = None,
    ) -> tuple[ProjectRecord, ProjectConfig, ProjectManifest]:
        """Create a new YouTube Shorts project from a natural-language prompt."""
        if not prompt or not prompt.strip():
            raise ProjectEngineError("Prompt cannot be empty.")
        if renderer is not None and renderer not in SUPPORTED_RENDERERS:
            raise ProjectEngineError(
                f"Unsupported renderer '{renderer}'. Supported renderers: {', '.join(SUPPORTED_RENDERERS)}."
            )

        self.paths.ensure_runtime_dirs()
        self.registry.initialize()

        resolved_title = title.strip() if title and title.strip() else derive_title_from_prompt(prompt)
        project_id = self._generate_unique_project_id(resolved_title)
        project_dir = (self.paths.projects_dir / project_id).resolve()

        template_data = self._load_template(template)
        video_data = dict(template_data.get("video", {}))
        if target_duration is not None:
            video_data["target_duration"] = target_duration
            if int(video_data.get("minimum_duration", 30)) > target_duration:
                video_data["minimum_duration"] = target_duration

        creative_data = dict(template_data.get("creative", {}))
        creative_data["original_prompt"] = prompt
        if visual_style is not None:
            creative_data["visual_style"] = visual_style.value

        publishing_data = dict(template_data.get("publishing", {}))
        production_data = {"renderer": renderer} if renderer is not None else {}

        config = ProjectConfig.model_validate(
            {
                "project": ProjectMeta(
                    id=project_id,
                    title=resolved_title,
                    format=ProjectFormat.YOUTUBE_SHORT,
                    status=LifecycleStage.DRAFT,
                ).model_dump(mode="python"),
                "video": VideoConfig.model_validate(video_data).model_dump(mode="python"),
                "creative": CreativeConfig.model_validate(creative_data).model_dump(mode="python"),
                "production": production_data,
                "publishing": publishing_data,
            }
        )

        now = utc_now()
        manifest = ProjectManifest(
            schema_version=SCHEMA_VERSION,
            config_version=CONFIG_VERSION,
            project_id=project_id,
            title=resolved_title,
            directory_name=project_dir.name,
            format=ProjectFormat.YOUTUBE_SHORT,
            original_prompt=prompt,
            created_at=now,
            updated_at=now,
            lifecycle_status=LifecycleStage.DRAFT,
            failed_stage=None,
            completed_stages=[],
            artifacts={
                "original_prompt": ORIGINAL_PROMPT_FILENAME,
                "project_config": PROJECT_CONFIG_FILENAME,
                "asset_manifest": ASSET_MANIFEST_FILENAME,
                "approval_ledger": APPROVAL_LEDGER_FILENAME,
            },
            stage_history=[
                StageHistoryEntry(
                    timestamp=now,
                    from_stage=None,
                    to_stage=LifecycleStage.DRAFT,
                    event_type="initialized",
                    notes=f"Project initialized with template={template or 'default'}.",
                    evidence=[PROJECT_CONFIG_FILENAME, ORIGINAL_PROMPT_FILENAME],
                )
            ],
        )

        asset_manifest = AssetManifest(
            schema_version=SCHEMA_VERSION,
            project_id=project_id,
            updated_at=now,
            assets=[],
        )
        approval_ledger = ApprovalLedger(
            schema_version=SCHEMA_VERSION,
            project_id=project_id,
            updated_at=now,
            records=[],
        )

        try:
            project_dir.mkdir(parents=True, exist_ok=False)
            for subdir in PROJECT_REQUIRED_DIRS:
                (project_dir / subdir).mkdir(parents=True, exist_ok=True)

            (project_dir / ORIGINAL_PROMPT_FILENAME).write_text(prompt, encoding="utf-8")
            (project_dir / PROJECT_CONFIG_FILENAME).write_text(
                yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False),
                encoding="utf-8",
            )
            manifest_path = project_dir / PROJECT_MANIFEST_FILENAME
            manifest_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
            (project_dir / ASSET_MANIFEST_FILENAME).write_text(
                asset_manifest.model_dump_json(indent=2) + "\n",
                encoding="utf-8",
            )
            (project_dir / APPROVAL_LEDGER_FILENAME).write_text(
                approval_ledger.model_dump_json(indent=2) + "\n",
                encoding="utf-8",
            )

            record = self.registry.register_project(
                manifest=manifest,
                project_dir=project_dir,
                manifest_path=manifest_path,
            )
            return record, config, manifest
        except Exception:
            if project_dir.exists():
                shutil.rmtree(project_dir, ignore_errors=True)
            raise

    def list_projects(
        self,
        *,
        status: LifecycleStage | None = None,
    ) -> list[ProjectRecord]:
        """List registered projects from SQLite."""
        self.registry.initialize()
        return self.registry.list_projects(status=status)

    def show_project(self, project_id: str) -> ProjectDetails:
        """Load full project configuration, manifest, approvals, and discovered artifacts."""
        record = self.registry.get_project(project_id)
        project_dir = record.project_dir

        config = ProjectConfig.model_validate(
            yaml.safe_load((project_dir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
        )
        manifest = ProjectManifest.model_validate(
            json.loads((project_dir / PROJECT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        )
        approvals = self.approval_manager.load_ledger(project_dir, project_id)

        artifacts = sorted(
            path.relative_to(project_dir)
            for path in project_dir.rglob("*")
            if path.is_file() and not path.name.startswith(".")
        )
        return ProjectDetails(
            record=record,
            config=config,
            manifest=manifest,
            artifacts=artifacts,
            approvals=approvals,
        )

    def status_project(self, project_id: str) -> ProjectStatusReport:
        """Return current stage, completed stages, and remaining stages for a project."""
        record = self.registry.get_project(project_id)
        manifest = ProjectManifest.model_validate(
            json.loads((record.project_dir / PROJECT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        )
        completed_set = set(manifest.completed_stages)
        active_stage = manifest.failed_stage or manifest.lifecycle_status
        remaining = [
            stage
            for stage in PIPELINE_STAGES
            if stage not in completed_set and stage != active_stage
        ]
        return ProjectStatusReport(
            project_id=manifest.project_id,
            title=manifest.title,
            current_stage=manifest.lifecycle_status,
            failed_stage=manifest.failed_stage,
            completed_stages=list(manifest.completed_stages),
            remaining_stages=remaining,
            stage_history=list(manifest.stage_history),
        )

    def validate_project(self, project_id: str) -> ProjectValidationResult:
        """Validate files, configuration schema, directory layout, manifests, and lifecycle consistency."""
        errors: list[str] = []
        warnings: list[str] = []

        try:
            record = self.registry.get_project(project_id)
        except Exception as exc:
            return ProjectValidationResult(project_id=project_id, errors=[str(exc)])

        project_dir = record.project_dir
        if not project_dir.is_dir():
            return ProjectValidationResult(
                project_id=project_id,
                errors=[f"Project directory does not exist: {project_dir}"],
            )

        for subdir in PROJECT_REQUIRED_DIRS:
            if not (project_dir / subdir).is_dir():
                errors.append(f"Missing required directory: {subdir}/")

        config_path = project_dir / PROJECT_CONFIG_FILENAME
        config: ProjectConfig | None = None
        if not config_path.is_file():
            errors.append(f"Missing required file: {PROJECT_CONFIG_FILENAME}")
        else:
            try:
                raw_yaml = yaml.safe_load(config_path.read_text(encoding="utf-8"))
                config = ProjectConfig.model_validate(raw_yaml)
                if config.project.id != project_id:
                    errors.append(
                        f"project.yaml id '{config.project.id}' does not match '{project_id}'."
                    )
            except Exception as exc:
                errors.append(f"Invalid {PROJECT_CONFIG_FILENAME}: {exc}")

        manifest_path = project_dir / PROJECT_MANIFEST_FILENAME
        manifest: ProjectManifest | None = None
        if not manifest_path.is_file():
            errors.append(f"Missing required file: {PROJECT_MANIFEST_FILENAME}")
        else:
            try:
                manifest = ProjectManifest.model_validate(
                    json.loads(manifest_path.read_text(encoding="utf-8"))
                )
                if manifest.project_id != project_id:
                    errors.append(
                        f"{PROJECT_MANIFEST_FILENAME} project_id '{manifest.project_id}' does not match '{project_id}'."
                    )
            except Exception as exc:
                errors.append(f"Invalid {PROJECT_MANIFEST_FILENAME}: {exc}")

        prompt_path = project_dir / ORIGINAL_PROMPT_FILENAME
        if not prompt_path.is_file():
            errors.append(f"Missing required file: {ORIGINAL_PROMPT_FILENAME}")
        elif config is not None:
            saved_prompt = prompt_path.read_text(encoding="utf-8")
            if saved_prompt != config.creative.original_prompt:
                errors.append(
                    f"{ORIGINAL_PROMPT_FILENAME} content diverges from project.yaml creative.original_prompt."
                )

        if config is not None and manifest is not None:
            if config.creative.original_prompt != manifest.original_prompt:
                errors.append(
                    "original_prompt diverges between project.yaml and project_manifest.json."
                )
            if config.project.status != manifest.lifecycle_status:
                errors.append(
                    f"Lifecycle status mismatch: project.yaml={config.project.status.value}, "
                    f"manifest={manifest.lifecycle_status.value}."
                )

        # Asset manifest integrity
        asset_manifest_path = project_dir / ASSET_MANIFEST_FILENAME
        if not asset_manifest_path.is_file():
            errors.append(f"Missing required file: {ASSET_MANIFEST_FILENAME}")
        else:
            try:
                asset_manifest = AssetManifest.model_validate(
                    json.loads(asset_manifest_path.read_text(encoding="utf-8"))
                )
                for asset in asset_manifest.assets:
                    asset_file = project_dir / asset.relative_path
                    if not asset_file.is_file():
                        errors.append(
                            f"Asset '{asset.asset_id}' missing on disk: {asset.relative_path}"
                        )
                    else:
                        actual_size = asset_file.stat().st_size
                        if actual_size != asset.size_bytes:
                            errors.append(
                                f"Asset '{asset.asset_id}' size mismatch: expected {asset.size_bytes}, got {actual_size}"
                            )
                        actual_sha = compute_sha256(asset_file)
                        if actual_sha != asset.sha256:
                            errors.append(
                                f"Asset '{asset.asset_id}' SHA-256 mismatch: expected {asset.sha256}, got {actual_sha}"
                            )
            except Exception as exc:
                errors.append(f"Invalid {ASSET_MANIFEST_FILENAME}: {exc}")

        # Approval ledger & checksum reconciliation
        approval_path = project_dir / APPROVAL_LEDGER_FILENAME
        if not approval_path.is_file():
            errors.append(f"Missing required file: {APPROVAL_LEDGER_FILENAME}")
        else:
            try:
                _, invalidations = self.approval_manager.reconcile_approvals(project_dir)
                if invalidations:
                    errors.extend(invalidations)
            except Exception as exc:
                errors.append(f"Invalid {APPROVAL_LEDGER_FILENAME}: {exc}")

        # Registry consistency check
        errors.extend(self.registry.verify_consistency(project_id))

        return ProjectValidationResult(
            project_id=project_id,
            errors=errors,
            warnings=warnings,
        )

    @staticmethod
    def _save_project_config(project_dir: Path, config: ProjectConfig) -> None:
        (project_dir / PROJECT_CONFIG_FILENAME).write_text(
            yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False),
            encoding="utf-8",
        )

    @staticmethod
    def _save_project_manifest(project_dir: Path, manifest: ProjectManifest) -> None:
        (project_dir / PROJECT_MANIFEST_FILENAME).write_text(
            manifest.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

    def render_project(
        self,
        project_id: str,
        *,
        preview: bool = False,
        scene_id: str | None = None,
        output_version: str | None = None,
        overwrite: bool = False,
        resume: bool = False,
        fps: int | None = None,
        with_audio: bool = False,
        renderer_name: str | None = None,
        renderer: Renderer | None = None,
        auditor: QualityAuditor | None = None,
    ) -> RenderOutcome:
        """Render a project's storyboard into a vertical MP4 and integrate with lifecycle/QA."""
        record = self.registry.get_project(project_id)
        project_dir = record.project_dir

        config = ProjectConfig.model_validate(
            yaml.safe_load((project_dir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
        )
        manifest = ProjectManifest.model_validate(
            json.loads((project_dir / PROJECT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        )

        status = manifest.lifecycle_status
        if status in (LifecycleStage.DRAFT, LifecycleStage.RESEARCH, LifecycleStage.SCRIPT):
            raise ProjectEngineError(
                f"Project '{project_id}' is at '{status.value}'; advance to 'storyboard' before rendering."
            )
        if status == LifecycleStage.FAILED:
            raise ProjectEngineError(
                f"Project '{project_id}' is in 'failed' state (failed_stage={manifest.failed_stage}); "
                "resume it before rendering."
            )
        if status == LifecycleStage.PUBLISHED:
            raise ProjectEngineError(f"Cannot re-render published project '{project_id}'.")

        sb_path = project_dir / "storyboard" / "storyboard.json"
        if not sb_path.is_file():
            raise ProjectEngineError(f"Storyboard file missing: {sb_path}")
        try:
            storyboard = Storyboard.model_validate(json.loads(sb_path.read_text(encoding="utf-8")))
        except Exception as exc:
            raise ProjectEngineError(f"Invalid storyboard.json: {exc}") from exc
        if storyboard.project_id != project_id:
            raise ProjectEngineError(
                f"Storyboard project_id '{storyboard.project_id}' does not match '{project_id}'."
            )

        version_tag = output_version or "v1"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", version_tag):
            raise ProjectEngineError(f"Invalid output version '{version_tag}'.")

        if scene_id is not None:
            output_path = project_dir / "renders" / f"scene_{scene_id}_{version_tag}.mp4"
        elif preview:
            output_path = project_dir / "renders" / f"preview_{version_tag}.mp4"
        else:
            output_path = project_dir / "renders" / f"final_{version_tag}.mp4"

        if output_path.exists() and not overwrite:
            raise ProjectEngineError(
                f"Output video already exists: {output_path}. "
                "Use --overwrite or specify a new --output-version."
            )

        # Pre-validate timeline & project-local assets before mutating lifecycle
        try:
            timeline = TimelineCalculator.build(
                storyboard,
                config.video,
                preview=preview,
                fps_override=fps,
            )
            if scene_id is not None:
                timeline.get_scene(scene_id)
            AssetResolver.resolve_storyboard_assets(project_dir=project_dir, storyboard=storyboard)
        except (TimelineError, AssetResolutionError) as exc:
            raise ProjectEngineError(str(exc)) from exc

        if renderer is not None:
            active_renderer = renderer
        else:
            selected_renderer_name = renderer_name or config.production.renderer or "code_driven"
            try:
                active_renderer = resolve_renderer(selected_renderer_name)
            except RenderError as exc:
                raise ProjectEngineError(str(exc)) from exc
        active_auditor = auditor or VideoQualityAuditor()
        is_full_final = (not preview) and (scene_id is None)

        if is_full_final:
            if status == LifecycleStage.STORYBOARD:
                manifest = self.lifecycle.transition(
                    project_id=project_id,
                    target_stage=LifecycleStage.ASSETS,
                    notes="Assets verified for rendering.",
                )
                status = manifest.lifecycle_status

            if status == LifecycleStage.ASSETS:
                plan_path = project_dir / "production" / "render_plan.json"
                plan_path.parent.mkdir(parents=True, exist_ok=True)
                plan_path.write_text(
                    json.dumps(
                        {
                            "project_id": project_id,
                            "fps": timeline.fps,
                            "width": timeline.width,
                            "height": timeline.height,
                            "total_frames": timeline.total_frames,
                            "total_duration_seconds": timeline.total_duration_seconds,
                            "scenes": [s.scene.scene_id for s in timeline.scenes],
                        },
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
                config.production.assets_generated = True
                config.production.status = ProductionStatus.IN_PROGRESS
                self._save_project_config(project_dir, config)
                manifest = self.lifecycle.transition(
                    project_id=project_id,
                    target_stage=LifecycleStage.PRODUCTION,
                    notes="Prepared production render plan.",
                )
                status = manifest.lifecycle_status

            if status == LifecycleStage.PRODUCTION:
                plan_path = project_dir / "production" / "render_plan.json"
                if not plan_path.is_file():
                    plan_path.parent.mkdir(parents=True, exist_ok=True)
                    plan_path.write_text(
                        json.dumps({"project_id": project_id, "scenes": len(timeline.scenes)}) + "\n",
                        encoding="utf-8",
                    )
                config.production.assets_generated = True
                config.production.status = ProductionStatus.IN_PROGRESS
                self._save_project_config(project_dir, config)

                if with_audio:
                    try:
                        self._ensure_audio_mix_for_render(
                            project_dir=project_dir,
                            project_id=project_id,
                            target_duration=timeline.total_duration_seconds,
                        )
                    except AudioError as exc:
                        self.lifecycle.fail_stage(
                            project_id=project_id,
                            error_message=f"Audio preparation failed: {exc}",
                        )
                        raise ProjectEngineError(f"Audio preparation failed: {exc}") from exc
                else:
                    audio_manifest_file = project_dir / AUDIO_MANIFEST_FILENAME
                    if not audio_manifest_file.is_file():
                        self.audio_engine.save_manifest(
                            project_dir,
                            AudioProjectManifest(
                                project_id=project_id,
                                updated_at=utc_now(),
                                audio_mode="video_only",
                            ),
                        )

                manifest = self.lifecycle.transition(
                    project_id=project_id,
                    target_stage=LifecycleStage.AUDIO_GENERATION,
                    notes=(
                        "Audio prepared for rendering."
                        if with_audio
                        else "Video-only render path recorded."
                    ),
                )
                status = manifest.lifecycle_status

            if status == LifecycleStage.AUDIO_GENERATION:
                if with_audio:
                    try:
                        self._ensure_audio_mix_for_render(
                            project_dir=project_dir,
                            project_id=project_id,
                            target_duration=timeline.total_duration_seconds,
                        )
                    except AudioError as exc:
                        self.lifecycle.fail_stage(
                            project_id=project_id,
                            error_message=f"Audio preparation failed: {exc}",
                        )
                        raise ProjectEngineError(f"Audio preparation failed: {exc}") from exc
                manifest = self.lifecycle.transition(
                    project_id=project_id,
                    target_stage=LifecycleStage.RENDERING,
                    notes="Entered rendering stage.",
                )
                status = manifest.lifecycle_status

        render_req = RenderRequest(
            project_id=project_id,
            project_dir=project_dir,
            storyboard=storyboard,
            video_config=config.video,
            output_path=output_path,
            preview=preview,
            scene_id=scene_id,
            output_version=version_tag,
            overwrite=overwrite,
            resume=resume,
            fps=fps,
        )

        try:
            render_result = active_renderer.render(render_req)
            if with_audio and scene_id is None:
                mix_path = self._ensure_audio_mix_for_render(
                    project_dir=project_dir,
                    project_id=project_id,
                    target_duration=render_result.duration_seconds,
                )
                FFmpegComposer().mux_audio_video(
                    video_path=render_result.output_path,
                    audio_path=mix_path,
                    output_path=render_result.output_path,
                )
                render_result = RenderResult(
                    output_path=render_result.output_path,
                    duration_seconds=render_result.duration_seconds,
                    width=render_result.width,
                    height=render_result.height,
                    fps=render_result.fps,
                    renderer_name=render_result.renderer_name,
                    output_checksum=compute_sha256(render_result.output_path),
                    frame_count=render_result.frame_count,
                    preview=render_result.preview,
                    scene_outputs=render_result.scene_outputs,
                    warnings=render_result.warnings,
                )
        except Exception as exc:
            if is_full_final and status not in (LifecycleStage.FAILED, LifecycleStage.PUBLISHED):
                self.lifecycle.fail_stage(
                    project_id=project_id,
                    error_message=f"Render failed: {exc}",
                )
                config = ProjectConfig.model_validate(
                    yaml.safe_load((project_dir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
                )
                config.production.status = ProductionStatus.FAILED
                self._save_project_config(project_dir, config)
            raise ProjectEngineError(f"Rendering failed: {exc}") from exc

        rel_output = str(render_result.output_path.relative_to(project_dir))
        config = ProjectConfig.model_validate(
            yaml.safe_load((project_dir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
        )
        manifest = ProjectManifest.model_validate(
            json.loads((project_dir / PROJECT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        )

        if not is_full_final:
            artifact_key = (
                f"scene_{scene_id}_{version_tag}" if scene_id else f"preview_{version_tag}"
            )
            manifest = manifest.model_copy(
                update={
                    "updated_at": utc_now(),
                    "artifacts": {**manifest.artifacts, artifact_key: rel_output},
                }
            )
            self._save_project_manifest(project_dir, manifest)
            return RenderOutcome(
                project_id=project_id,
                render_result=render_result,
                qa_report=None,
                lifecycle_status=manifest.lifecycle_status,
                invalidated_approvals=[],
            )

        # Full final render: update artifacts, asset manifest, and reconcile approvals
        config.production.renderer = render_result.renderer_name
        config.production.render_completed = True
        config.production.status = ProductionStatus.COMPLETED
        self._save_project_config(project_dir, config)

        AssetResolver.register_asset(
            project_dir=project_dir,
            project_id=project_id,
            asset_id=f"final-video-{version_tag}",
            asset_type=AssetType.VIDEO,
            relative_path=rel_output,
            source=render_result.renderer_name,
            metadata={
                "width": render_result.width,
                "height": render_result.height,
                "fps": render_result.fps,
                "duration_seconds": render_result.duration_seconds,
                "version": version_tag,
            },
        )
        _, invalidations = self.approval_manager.reconcile_approvals(project_dir)
        invalidations.extend(
            self.approval_manager.invalidate_if_artifact_replaced(
                project_dir,
                ApprovalStage.FINAL_VIDEO,
                rel_output,
            )
        )

        qa_report = active_auditor.audit(
            QualityAuditRequest(
                project_id=project_id,
                project_dir=project_dir,
                video_path=render_result.output_path,
                config=config,
                expected_width=render_result.width,
                expected_height=render_result.height,
                expected_fps=render_result.fps,
                expected_duration_seconds=timeline.total_duration_seconds,
                scene_outputs=render_result.scene_outputs or None,
                require_audio=with_audio,
            )
        )
        qa_path = project_dir / QUALITY_REPORT_FILENAME
        qa_path.parent.mkdir(parents=True, exist_ok=True)
        qa_path.write_text(qa_report.model_dump_json(indent=2) + "\n", encoding="utf-8")

        config = ProjectConfig.model_validate(
            yaml.safe_load((project_dir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
        )
        config.production.qa_passed = qa_report.passed
        self._save_project_config(project_dir, config)

        manifest = ProjectManifest.model_validate(
            json.loads((project_dir / PROJECT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        )
        manifest = manifest.model_copy(
            update={
                "updated_at": utc_now(),
                "artifacts": {
                    **manifest.artifacts,
                    "final_video": rel_output,
                    "qa_report": QUALITY_REPORT_FILENAME,
                },
            }
        )
        self._save_project_manifest(project_dir, manifest)

        if not qa_report.passed:
            if manifest.lifecycle_status in (
                LifecycleStage.RENDERING,
                LifecycleStage.QUALITY_CHECK,
            ):
                manifest = self.lifecycle.fail_stage(
                    project_id=project_id,
                    error_message=qa_report.summary,
                )
            return RenderOutcome(
                project_id=project_id,
                render_result=render_result,
                qa_report=qa_report,
                lifecycle_status=manifest.lifecycle_status,
                invalidated_approvals=invalidations,
            )

        if manifest.lifecycle_status == LifecycleStage.RENDERING:
            manifest = self.lifecycle.transition(
                project_id=project_id,
                target_stage=LifecycleStage.QUALITY_CHECK,
                notes=f"Rendered {rel_output} ({render_result.width}x{render_result.height}).",
            )
        if manifest.lifecycle_status == LifecycleStage.QUALITY_CHECK:
            manifest = self.lifecycle.transition(
                project_id=project_id,
                target_stage=LifecycleStage.REVIEW,
                notes="Technical render QA passed; ready for human review.",
            )

        return RenderOutcome(
            project_id=project_id,
            render_result=render_result,
            qa_report=qa_report,
            lifecycle_status=manifest.lifecycle_status,
            invalidated_approvals=invalidations,
        )

    def inspect_render(self, project_id: str) -> RenderInspection:
        """Inspect rendered video artifacts, FFprobe metadata, and latest QA report."""
        record = self.registry.get_project(project_id)
        project_dir = record.project_dir

        config = ProjectConfig.model_validate(
            yaml.safe_load((project_dir / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
        )
        manifest = ProjectManifest.model_validate(
            json.loads((project_dir / PROJECT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        )
        renders_dir = project_dir / "renders"
        render_files = (
            sorted(p for p in renders_dir.glob("*.mp4") if p.is_file())
            if renders_dir.is_dir()
            else []
        )

        active_video: Path | None = None
        if "final_video" in manifest.artifacts:
            candidate = project_dir / manifest.artifacts["final_video"]
            if candidate.is_file():
                active_video = candidate
        if active_video is None and render_files:
            active_video = render_files[-1]

        probe_info: VideoProbeInfo | None = None
        probe_error: str | None = None
        if active_video is not None:
            try:
                probe_info = probe_video(active_video)
            except VideoProbeError as exc:
                probe_error = str(exc)

        qa_report: QualityReport | None = None
        qa_path = project_dir / QUALITY_REPORT_FILENAME
        if qa_path.is_file():
            qa_report = QualityReport.model_validate(
                json.loads(qa_path.read_text(encoding="utf-8"))
            )

        return RenderInspection(
            project_id=project_id,
            config=config,
            manifest=manifest,
            render_files=render_files,
            active_video=active_video,
            probe_info=probe_info,
            probe_error=probe_error,
            qa_report=qa_report,
        )

    def _ensure_audio_mix_for_render(
        self,
        *,
        project_dir: Path,
        project_id: str,
        target_duration: float,
    ) -> Path:
        mix_path = project_dir / FINAL_AUDIO_MIX_FILENAME
        qa_path = project_dir / AUDIO_QA_REPORT_FILENAME
        if mix_path.is_file() and qa_path.is_file():
            from studio.audio.providers.base import probe_audio_file

            info = probe_audio_file(mix_path)
            if abs(info.duration_seconds - target_duration) <= 0.35:
                return mix_path

        manifest = self.audio_engine.load_manifest(project_dir, project_id)
        script_path = project_dir / NARRATION_SCRIPT_FILENAME
        if not manifest.narration_segments and script_path.is_file():
            self.audio_engine.generate_narration(
                project_dir=project_dir,
                project_id=project_id,
                script_file=script_path,
            )
            manifest = self.audio_engine.load_manifest(project_dir, project_id)

        if not manifest.narration_segments and not (
            project_dir / "audio" / "mix_spec.json"
        ).is_file():
            raise AudioError(
                "No narration script, synthesized segments, or mix spec found for --with-audio."
            )

        mix_outcome = self.audio_engine.mix_audio(
            project_dir=project_dir,
            project_id=project_id,
            target_video_duration=target_duration,
            overwrite=True,
        )
        if not mix_outcome.qa_report.passed:
            raise AudioError(mix_outcome.qa_report.summary)
        return mix_outcome.mix_path

    def generate_audio(
        self,
        project_id: str,
        *,
        script_file: Path | None = None,
        provider: str | None = None,
        voice: str | None = None,
        subtitle_mode: SubtitleMode = "phrase",
    ) -> NarrationGenerationOutcome:
        """Synthesize narration segments and timed subtitles for a project."""
        record = self.registry.get_project(project_id)
        try:
            return self.audio_engine.generate_narration(
                project_dir=record.project_dir,
                project_id=project_id,
                script_file=script_file,
                provider_override=provider,
                voice_override=voice,
                subtitle_mode=subtitle_mode,
            )
        except (AudioError, ValueError) as exc:
            raise ProjectEngineError(f"Audio generation failed: {exc}") from exc

    def mix_audio(
        self,
        project_id: str,
        *,
        music_file: Path | None = None,
        music_volume: float = 0.25,
        music_loop: bool = False,
        ducking_enabled: bool = True,
        sfx_configs: list[tuple[Path, float, str | None, str | None]] | None = None,
        target_duration: float | None = None,
        overwrite: bool = True,
    ) -> AudioMixOutcome:
        """Mix narration, music, and SFX into final_mix.wav and run AudioQualityAuditor."""
        record = self.registry.get_project(project_id)
        project_dir = record.project_dir
        try:
            outcome = self.audio_engine.mix_audio(
                project_dir=project_dir,
                project_id=project_id,
                music_file=music_file,
                music_volume=music_volume,
                music_loop=music_loop,
                ducking_enabled=ducking_enabled,
                sfx_configs=sfx_configs,
                target_video_duration=target_duration,
                overwrite=overwrite,
            )
        except (AudioError, ValueError) as exc:
            raise ProjectEngineError(f"Audio mixing failed: {exc}") from exc

        manifest = ProjectManifest.model_validate(
            json.loads((project_dir / PROJECT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        )
        if manifest.lifecycle_status == LifecycleStage.PRODUCTION and outcome.qa_report.passed:
            self.lifecycle.transition(
                project_id=project_id,
                target_stage=LifecycleStage.AUDIO_GENERATION,
                notes="Audio mix and QA completed.",
            )
        return outcome

    def inspect_audio(
        self,
        project_id: str,
    ) -> tuple[AudioProjectManifest, AudioQualityReport | None]:
        """Return a project's audio manifest and latest audio QA report."""
        record = self.registry.get_project(project_id)
        project_dir = record.project_dir
        manifest = self.audio_engine.load_manifest(project_dir, project_id)
        qa_path = project_dir / AUDIO_QA_REPORT_FILENAME
        qa_report = (
            AudioQualityReport.model_validate(json.loads(qa_path.read_text(encoding="utf-8")))
            if qa_path.is_file()
            else None
        )
        return manifest, qa_report

    def create_from_prompt(
        self,
        prompt: str,
        *,
        duration_seconds: int | None = None,
        language: str | None = None,
        visual_style: VisualStyle | None = None,
        renderer: Literal["code_driven", "hyperframes"] | None = None,
        research_enabled: bool | None = None,
        llm_provider: IntelligenceLLMProvider | None = None,
        search_provider: ResearchSearchProvider | None = None,
        search_provider_name: str | None = None,
        model: str | None = None,
        tts_provider: TTSProviderType = TTSProviderType.EDGE_TTS,
        tts_voice: str = "en-US-AndrewNeural",
        tts_speed: float = 1.05,
        template: str | None = "cinematic",
    ) -> CreativePipelineResult:
        """Create a project and run Stage 4 intelligence from a single prompt, stopping for review."""
        if not prompt or not prompt.strip():
            raise ProjectEngineError("Prompt cannot be empty.")

        resolved_llm: IntelligenceLLMProvider
        if llm_provider is not None:
            resolved_llm = llm_provider
        else:
            cfg = LLMConfig(model=model) if model else LLMConfig()
            resolved_llm = OpenRouterProvider(cfg)
            ok, msg = resolved_llm.health_check()
            if not ok:
                raise ProjectEngineError(
                    f"{msg} (OpenRouter is optional: use 'studio create' + 'studio creative ...' "
                    "when operating via a coding agent without LLM API credentials.)"
                )

        resolved_search: ResearchSearchProvider | None = search_provider
        if resolved_search is None and research_enabled is not False:
            try:
                resolved_search = resolve_search_provider(search_provider_name)
            except ResearchProviderError as exc:
                raise ProjectEngineError(str(exc)) from exc

        record, _, _ = self.create_project(
            prompt=prompt,
            template=template,
            visual_style=visual_style,
            target_duration=duration_seconds,
            renderer=renderer,
        )

        intel_engine = CreativeIntelligenceEngine(
            llm_provider=resolved_llm,
            search_provider=resolved_search,
            lifecycle_manager=self.lifecycle,
        )
        try:
            return intel_engine.run_from_prompt(
                project_dir=record.project_dir,
                project_id=record.id,
                prompt=prompt,
                duration_seconds=duration_seconds,
                language=language,
                style=visual_style,
                renderer_preference=renderer,
                research_enabled=research_enabled,
                tts_provider=tts_provider,
                tts_voice=tts_voice,
                tts_speed=tts_speed,
                advance_lifecycle=True,
            )
        except (
            LLMProviderError,
            ResearchProviderError,
            ScriptDurationExceededError,
            StoryboardPlanningError,
            ValueError,
        ) as exc:
            try:
                self.lifecycle.fail_stage(
                    project_id=record.id,
                    error_message=f"Creative intelligence pipeline failed: {exc}",
                )
            except Exception:
                pass
            raise ProjectEngineError(f"Creative generation failed for '{record.id}': {exc}") from exc

    def inspect_creative(self, project_id: str) -> CreativeInspectionBundle:
        """Load Stage 4 creative artifacts and refresh dependency staleness state."""
        record = self.registry.get_project(project_id)
        intel = CreativeIntelligenceEngine()
        try:
            return intel.inspect_bundle(project_dir=record.project_dir, project_id=project_id)
        except FileNotFoundError as exc:
            raise ProjectEngineError(str(exc)) from exc

    def check_creative_dependencies(self, project_id: str) -> GenerationMetadata:
        """Check on-disk checksums of creative artifacts and update staleness flags."""
        record = self.registry.get_project(project_id)
        intel = CreativeIntelligenceEngine()
        try:
            return intel.check_dependencies(project_dir=record.project_dir, project_id=project_id)
        except FileNotFoundError as exc:
            raise ProjectEngineError(str(exc)) from exc

    def revise_creative(
        self,
        project_id: str,
        *,
        artifact: Literal["brief", "research", "script", "storyboard", "production_plan"],
        updates: dict[str, Any] | None = None,
        new_payload: Any | None = None,
    ) -> GenerationMetadata:
        """Revise a Stage 4 creative artifact, archive old version, & invalidate dependents."""
        record = self.registry.get_project(project_id)
        intel = CreativeIntelligenceEngine()
        try:
            meta = intel.revise_artifact(
                project_dir=record.project_dir,
                project_id=project_id,
                artifact=artifact,
                updates=updates,
                new_payload=new_payload,
            )
            self.registry.sync_project_from_disk(record.project_dir)
            return meta
        except (FileNotFoundError, ValueError) as exc:
            raise ProjectEngineError(f"Creative revision failed: {exc}") from exc

    def gather_creative_research(
        self,
        project_id: str,
        *,
        queries: list[str],
        search_provider: ResearchSearchProvider | None = None,
        search_provider_name: str | None = None,
        max_results_per_query: int = 4,
    ) -> list[ResearchSource]:
        """Execute web search and store deduplicated sources cleanly without an LLM."""
        record = self.registry.get_project(project_id)
        try:
            resolved = search_provider or resolve_search_provider(search_provider_name)
            intel = CreativeIntelligenceEngine(search_provider=resolved)
            return intel.gather_research_sources(
                project_dir=record.project_dir,
                project_id=project_id,
                queries=queries,
                max_results_per_query=max_results_per_query,
            )
        except ResearchProviderError as exc:
            raise ProjectEngineError(str(exc)) from exc

    def compute_creative_budget(
        self,
        project_id: str,
        *,
        duration_seconds: float | None = None,
        voice: str = "en-US-AndrewNeural",
        speed: float = 1.05,
        segment_count: int = 4,
        avg_pause_ms: int = 250,
    ) -> WordBudget:
        """Compute deterministic voice-aware spoken-word budget for a project."""
        record = self.registry.get_project(project_id)
        cfg = self.show_project(project_id).config
        target = float(duration_seconds) if duration_seconds is not None else float(cfg.video.target_duration)
        language = "en-US"
        brief_path = record.project_dir / "creative" / "brief.json"
        if brief_path.is_file():
            try:
                brief = CreativeBriefSpec.model_validate(json.loads(brief_path.read_text(encoding="utf-8")))
                language = brief.language
            except Exception:
                pass
        return CreativeIntelligenceEngine.compute_word_budget(
            target_duration_seconds=target,
            voice=voice,
            language=language,
            speed=speed,
            segment_count=segment_count,
            avg_pause_ms=avg_pause_ms,
        )

    def commit_creative_package(
        self,
        project_id: str,
        *,
        brief_file: Path,
        script_file: Path,
        storyboard_file: Path,
        research_file: Path | None = None,
        operator: str = "coding_agent",
        operator_model: str = "agent",
    ) -> CreativePipelineResult:
        """Validate & commit agent-authored creative artifacts, stopping at storyboard for review."""
        record = self.registry.get_project(project_id)

        def _load_json(path: Path, label: str) -> Any:
            resolved = path.expanduser().resolve()
            if not resolved.is_file():
                raise ProjectEngineError(f"{label} file not found: {path}")
            try:
                return json.loads(resolved.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ProjectEngineError(f"Invalid JSON in {label} file '{path}': {exc}") from exc

        try:
            brief = CreativeBriefSpec.model_validate(_load_json(brief_file, "brief"))
            script = ScriptPlan.model_validate(_load_json(script_file, "script"))
            storyboard = CreativeStoryboardPlan.model_validate(
                _load_json(storyboard_file, "storyboard")
            )
            research = (
                ResearchReport.model_validate(_load_json(research_file, "research"))
                if research_file is not None
                else None
            )
            intel = CreativeIntelligenceEngine(lifecycle_manager=self.lifecycle)
            return intel.commit_creative_package(
                project_dir=record.project_dir,
                project_id=project_id,
                brief=brief,
                script=script,
                storyboard=storyboard,
                research=research,
                operator_provider=operator,
                operator_model=operator_model,
                advance_lifecycle=True,
            )
        except (
            ResearchProviderError,
            ScriptDurationExceededError,
            StoryboardPlanningError,
            ValueError,
        ) as exc:
            raise ProjectEngineError(f"Creative package commit failed for '{project_id}': {exc}") from exc

    def plan_creative_regeneration(self, project_id: str) -> RegenerationPlan:
        """Analyze dependency hashes and return the minimal deterministic regeneration plan."""
        record = self.registry.get_project(project_id)
        coordinator = RegenerationCoordinator(
            lifecycle_manager=self.lifecycle,
            references_dir=self.paths.references_dir,
        )
        _, plan = coordinator.analyze(project_dir=record.project_dir, project_id=project_id)
        return plan

    def creative_contract(
        self,
        project_id: str,
        *,
        artifact: ArtifactName,
    ) -> ArtifactAuthoringContract:
        """Build a scoped machine-readable authoring contract for a creative artifact."""
        record = self.registry.get_project(project_id)
        coordinator = RegenerationCoordinator(
            lifecycle_manager=self.lifecycle,
            references_dir=self.paths.references_dir,
        )
        return coordinator.build_contract(
            project_dir=record.project_dir,
            project_id=project_id,
            artifact=artifact,
        )

    def regenerate_creative(
        self,
        project_id: str,
        *,
        drafts: dict[ArtifactName, dict[str, Any]] | None = None,
        draft_files: dict[ArtifactName, Path] | None = None,
        expected_hashes: dict[str, str] | None = None,
        auto_plan: bool = False,
        check_only: bool = False,
        operator: str = "coding_agent",
        operator_model: str = "agent",
    ) -> RegenerationOutcome:
        """Validate, atomically commit, and recalculate minimal creative regenerations."""
        record = self.registry.get_project(project_id)
        merged_drafts: dict[ArtifactName, dict[str, Any]] = dict(drafts or {})
        for art, path in (draft_files or {}).items():
            resolved = path.expanduser().resolve()
            if not resolved.is_file():
                raise ValidationFailureError(f"Draft file for '{art}' not found: {path}")
            try:
                merged_drafts[art] = json.loads(resolved.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValidationFailureError(f"Invalid JSON in '{art}' draft '{path}': {exc}") from exc

        coordinator = RegenerationCoordinator(
            lifecycle_manager=self.lifecycle,
            references_dir=self.paths.references_dir,
        )
        return coordinator.regenerate(
            project_dir=record.project_dir,
            project_id=project_id,
            drafts=merged_drafts,
            expected_hashes=expected_hashes,
            auto_plan=auto_plan,
            check_only=check_only,
            operator_provider=operator,
            operator_model=operator_model,
        )

    def add_reference(
        self,
        source: str,
        *,
        title: str | None = None,
        notes: str = "",
        rights: str = "",
    ) -> ReferenceEntry:
        """Add a local video or URL to the workspace reference library."""
        try:
            return self.reference_library.add_reference(
                source=source,
                title=title,
                user_notes=notes,
                rights_notes=rights,
            )
        except ReferenceInspectionError as exc:
            raise ProjectEngineError(str(exc)) from exc

    def list_references(self) -> list[ReferenceEntry]:
        """List all references stored in references/manifest.json."""
        return self.reference_library.list_references()

    def inspect_reference(self, reference_id: str) -> ReferenceEntry:
        """Inspect one reference entry and check for SHA-256 or analyzer staleness."""
        return self.reference_library.inspect_reference(reference_id)

    def analyze_reference(
        self,
        reference_id: str,
        *,
        max_frames: int = 6,
        extract_audio: bool = False,
        transcript_file: Path | None = None,
        analysis_file: Path | None = None,
    ) -> tuple[ReferenceEntry, ReferenceAnalysisReport]:
        """Inspect and analyze a registered reference video deterministically."""
        agent_payload: dict[str, Any] | None = None
        if analysis_file is not None:
            resolved = analysis_file.expanduser().resolve()
            if not resolved.is_file():
                raise ProjectEngineError(f"Agent analysis file not found: {analysis_file}")
            try:
                agent_payload = json.loads(resolved.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ProjectEngineError(f"Invalid JSON in analysis file '{analysis_file}': {exc}") from exc

        try:
            return self.reference_library.analyze_reference(
                reference_id,
                max_frames=max_frames,
                extract_audio=extract_audio,
                transcript_file=transcript_file,
                agent_analysis_payload=agent_payload,
            )
        except (ReferenceInspectionError, ValueError) as exc:
            raise ProjectEngineError(f"Reference analysis failed: {exc}") from exc

    def report_reference(self, reference_id: str) -> tuple[ReferenceEntry, ReferenceAnalysisReport, str]:
        """Load JSON + Markdown analysis report for a reference video."""
        return self.reference_library.load_report(reference_id)

    def attach_reference(self, project_id: str, reference_id: str) -> tuple[ReferenceEntry, ProjectManifest]:
        """Associate a reference with a project without invalidating research."""
        record = self.registry.get_project(project_id)
        entry = self.reference_library.attach_to_project(
            project_id=project_id,
            reference_id=reference_id,
        )
        manifest_path = record.project_dir / PROJECT_MANIFEST_FILENAME
        manifest = ProjectManifest.model_validate(json.loads(manifest_path.read_text(encoding="utf-8")))

        brief_path = record.project_dir / BRIEF_JSON_REL
        if brief_path.is_file():
            brief = CreativeBriefSpec.model_validate(json.loads(brief_path.read_text(encoding="utf-8")))
            if reference_id not in brief.reference_ids:
                updated_ids = [*brief.reference_ids, reference_id]
                self.revise_creative(
                    project_id,
                    artifact="brief",
                    updates={"reference_ids": updated_ids},
                )
        return entry, manifest

    def build_reference_profile(
        self,
        project_id: str,
        *,
        reference_ids: list[str] | None = None,
        excluded: list[str] | None = None,
        preferences: list[str] | None = None,
        profile_file: Path | None = None,
        affects_script: bool = False,
    ) -> ReferenceStyleProfile:
        """Synthesize a project ReferenceStyleProfile and selectively invalidate downstream artifacts."""
        record = self.registry.get_project(project_id)
        details = self.show_project(project_id)

        resolved_refs = list(reference_ids or [])
        if not resolved_refs:
            resolved_refs = [
                r.reference_id
                for r in self.reference_library.list_references()
                if project_id in r.associated_projects
            ]
        if not resolved_refs and (record.project_dir / BRIEF_JSON_REL).is_file():
            brief_obj = CreativeBriefSpec.model_validate(
                json.loads((record.project_dir / BRIEF_JSON_REL).read_text(encoding="utf-8"))
            )
            resolved_refs = list(brief_obj.reference_ids)
        if not resolved_refs:
            raise ProjectEngineError(
                f"No references attached to project '{project_id}'. "
                f"Attach one first with 'studio reference attach {project_id} <reference-id>'."
            )

        overrides: dict[str, Any] | None = None
        if profile_file is not None:
            resolved_pf = profile_file.expanduser().resolve()
            if not resolved_pf.is_file():
                raise ProjectEngineError(f"Profile overrides file not found: {profile_file}")
            try:
                overrides = json.loads(resolved_pf.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ProjectEngineError(f"Invalid JSON in profile file '{profile_file}': {exc}") from exc

        try:
            profile = self.reference_library.build_style_profile(
                project_id=project_id,
                original_prompt=details.config.creative.original_prompt,
                reference_ids=resolved_refs,
                excluded_characteristics=excluded,
                user_preferences=preferences,
                overrides=overrides,
                affects_script=affects_script,
            )
        except (ReferenceInspectionError, ValueError) as exc:
            raise ProjectEngineError(f"Failed to build reference profile: {exc}") from exc

        profile_path = record.project_dir / REFERENCE_PROFILE_JSON_REL
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = profile_path.with_suffix(".json.tmp")
        tmp_path.write_text(profile.model_dump_json(indent=2) + "\n", encoding="utf-8")
        tmp_path.replace(profile_path)

        # Register reference_profile artifact in project_manifest.json
        manifest = details.manifest
        artifacts = dict(manifest.artifacts)
        artifacts["creative_reference_profile"] = REFERENCE_PROFILE_JSON_REL
        self._save_project_manifest(
            record.project_dir,
            manifest.model_copy(update={"artifacts": artifacts, "updated_at": utc_now()}),
        )

        # If Stage 4 creative artifacts exist, link brief & selectively invalidate without touching research!
        brief_path = record.project_dir / BRIEF_JSON_REL
        if brief_path.is_file():
            self.revise_creative(
                project_id,
                artifact="brief",
                updates={
                    "reference_ids": profile.reference_ids,
                    "reference_style_profile_path": REFERENCE_PROFILE_JSON_REL,
                },
            )
            meta_path = record.project_dir / GENERATION_META_REL
            if meta_path.is_file():
                meta = GenerationMetadata.model_validate(
                    json.loads(meta_path.read_text(encoding="utf-8"))
                )
                arts = dict(meta.artifacts)
                if affects_script and "script" in arts:
                    arts["script"] = arts["script"].model_copy(
                        update={
                            "stale": True,
                            "stale_reason": "Reference style profile updated with affects_script=true.",
                        }
                    )
                for tgt in ("storyboard", "production_plan"):
                    if tgt in arts:
                        arts[tgt] = arts[tgt].model_copy(
                            update={
                                "stale": True,
                                "stale_reason": "Attached reference style profile updated.",
                            }
                        )
                updated_meta = meta.model_copy(
                    update={
                        "artifacts": arts,
                        "updated_at": utc_now(),
                    }
                )
                tmp_m = meta_path.with_suffix(".json.tmp")
                tmp_m.write_text(updated_meta.model_dump_json(indent=2) + "\n", encoding="utf-8")
                tmp_m.replace(meta_path)

        self.registry.sync_project_from_disk(record.project_dir)
        return profile
