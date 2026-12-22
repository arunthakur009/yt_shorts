"""Coordinating Creative Intelligence Engine with persistence, versioning, & dependency tracking."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from studio.audio.models import TTSProviderType
from studio.config import PROJECT_CONFIG_FILENAME, PROJECT_MANIFEST_FILENAME
from studio.intelligence.brief import BriefInterpreter
from studio.intelligence.models import (
    ArtifactProvenanceRecord,
    CreativeBriefSpec,
    CreativeStoryboardPlan,
    GenerationMetadata,
    ProductionPlan,
    ResearchReport,
    ResearchSource,
    ScriptPlan,
    WordBudget,
)
from studio.intelligence.planning import ProductionPlanner
from studio.intelligence.prompts import PROMPT_TEMPLATE_VERSION
from studio.intelligence.providers import IntelligenceLLMProvider, LLMConfigurationError
from studio.intelligence.research import (
    ResearchEngine,
    ResearchSearchProvider,
    verify_research_report,
)
from studio.intelligence.scripting import ScriptwritingEngine, calculate_word_budget
from studio.intelligence.storyboarding import StoryboardEngine, normalize_and_validate_storyboard
from studio.lifecycle import LifecycleManager
from studio.publishing.approvals import compute_sha256
from studio.schemas import (
    LifecycleStage,
    ProjectConfig,
    ProjectManifest,
    VideoConfig,
    VisualStyle,
    utc_now,
)

CREATIVE_DIR_REL = "creative"
BRIEF_JSON_REL = "creative/brief.json"
RESEARCH_JSON_REL = "creative/research.json"
RESEARCH_SOURCES_JSON_REL = "creative/research_sources.json"
REFERENCE_PROFILE_JSON_REL = "creative/reference_profile.json"
SCRIPT_JSON_REL = "creative/script.json"
STORYBOARD_JSON_REL = "creative/storyboard.json"
PRODUCTION_PLAN_JSON_REL = "creative/production_plan.json"
GENERATION_META_REL = "creative/generation_metadata.json"

ARTIFACT_REL_PATHS: dict[str, str] = {
    "brief": BRIEF_JSON_REL,
    "research": RESEARCH_JSON_REL,
    "script": SCRIPT_JSON_REL,
    "storyboard": STORYBOARD_JSON_REL,
    "production_plan": PRODUCTION_PLAN_JSON_REL,
}

# Downstream dependency DAG
ARTIFACT_DEPENDENCIES: dict[str, list[str]] = {
    "brief": ["research", "script", "storyboard", "production_plan"],
    "research": ["script", "storyboard", "production_plan"],
    "script": ["storyboard", "production_plan"],
    "storyboard": ["production_plan"],
    "production_plan": [],
}


@dataclass(frozen=True)
class CreativePipelineResult:
    """Complete bundle produced by `create-from-prompt`."""

    project_id: str
    brief: CreativeBriefSpec
    research: ResearchReport
    script: ScriptPlan
    storyboard: CreativeStoryboardPlan
    production_plan: ProductionPlan
    metadata: GenerationMetadata
    lifecycle_status: LifecycleStage


@dataclass(frozen=True)
class CreativeInspectionBundle:
    """Read-only inspection view of Stage 4 artifacts and dependency staleness."""

    project_id: str
    brief: CreativeBriefSpec | None
    research: ResearchReport | None
    script: ScriptPlan | None
    storyboard: CreativeStoryboardPlan | None
    production_plan: ProductionPlan | None
    metadata: GenerationMetadata


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


class CreativeIntelligenceEngine:
    """Orchestrates prompt -> brief -> research -> script -> storyboard -> production_plan."""

    def __init__(
        self,
        *,
        llm_provider: IntelligenceLLMProvider | None = None,
        search_provider: ResearchSearchProvider | None = None,
        lifecycle_manager: LifecycleManager | None = None,
    ) -> None:
        self.llm_provider = llm_provider
        self.search_provider = search_provider
        self.lifecycle_manager = lifecycle_manager
        self.brief_interpreter = BriefInterpreter(llm_provider) if llm_provider is not None else None
        self.research_engine = ResearchEngine(
            llm_provider=llm_provider,
            search_provider=search_provider,
        )
        self.script_engine = ScriptwritingEngine(llm_provider) if llm_provider is not None else None
        self.storyboard_engine = StoryboardEngine(llm_provider) if llm_provider is not None else None
        self.production_planner = ProductionPlanner()

    @staticmethod
    def _archive_if_exists(project_dir: Path, rel_path: str, version: int) -> None:
        target = project_dir / rel_path
        if not target.is_file():
            return
        history_dir = project_dir / CREATIVE_DIR_REL / "history"
        history_dir.mkdir(parents=True, exist_ok=True)
        archived = history_dir / f"v{version}_{target.name}"
        if not archived.exists():
            shutil.copy2(target, archived)

    @staticmethod
    def load_metadata(project_dir: Path, project_id: str) -> GenerationMetadata | None:
        path = project_dir / GENERATION_META_REL
        if not path.is_file():
            return None
        return GenerationMetadata.model_validate(json.loads(path.read_text(encoding="utf-8")))

    @staticmethod
    def _write_downstream_canonical_files(
        *,
        project_dir: Path,
        brief: CreativeBriefSpec,
        research: ResearchReport,
        script: ScriptPlan,
        storyboard: CreativeStoryboardPlan,
    ) -> None:
        """Write Stage 1-3 compatible files cleanly alongside creative/ artifacts."""
        key_facts = [c.statement for c in research.claims[:6]]
        core_brief = brief.to_core_brief(
            hook=script.hook,
            core_narrative=research.summary,
            key_facts=key_facts,
            call_to_action=script.call_to_action,
        )
        _atomic_write_text(
            project_dir / "brief" / "creative_brief.json",
            core_brief.model_dump_json(indent=2) + "\n",
        )

        # Human-readable research report for Stage 1-3 lifecycle evidence
        src_lines = [
            f"- [{s.source_id}] {s.title} ({s.url})"
            for s in research.sources
        ] or ["- None (external research disabled)"]
        claim_lines = [
            f"- **[{c.status.value}]** {c.statement} (sources: {', '.join(c.supporting_source_ids) or 'none'})"
            for c in research.claims
        ] or ["- None recorded"]
        research_md = (
            f"# Research Report: {brief.project_title}\n\n"
            f"**Question:** {research.research_question}\n\n"
            f"## Summary\n{research.summary}\n\n"
            f"## Sources\n" + "\n".join(src_lines) + "\n\n"
            "## Claims\n" + "\n".join(claim_lines) + "\n"
        )
        _atomic_write_text(project_dir / "research" / "research_report.md", research_md)

        # Human-readable script + Stage 3 NarrationScript JSON
        seg_lines = [
            f"### {seg.id} ({seg.role}, ~{seg.estimated_duration_seconds:.2f}s)\n{seg.text}\n"
            for seg in script.segments
        ]
        script_md = (
            f"# Script: {script.title}\n\n"
            f"**Voice:** {script.provider.value} / {script.voice} (speed={script.speed})\n"
            f"**Estimated duration:** {script.estimated_total_duration_seconds:.2f}s / {script.target_duration_seconds:.1f}s\n\n"
            + "\n".join(seg_lines)
        )
        _atomic_write_text(project_dir / "script" / "script.md", script_md)
        _atomic_write_text(
            project_dir / "audio" / "narration_script.json",
            script.to_narration_script().model_dump_json(indent=2) + "\n",
        )

        # Stage 2 Storyboard JSON
        _atomic_write_text(
            project_dir / "storyboard" / "storyboard.json",
            storyboard.to_stage2_storyboard().model_dump_json(indent=2) + "\n",
        )

        # Sync project.yaml title/duration/style/renderer without altering original_prompt
        cfg_path = project_dir / PROJECT_CONFIG_FILENAME
        if cfg_path.is_file():
            cfg = ProjectConfig.model_validate(
                yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            )
            cfg.project.title = brief.project_title
            cfg.video.fps = brief.fps
            cfg.video.target_duration = brief.target_duration_seconds
            if brief.target_duration_seconds < cfg.video.minimum_duration:
                cfg.video.minimum_duration = brief.target_duration_seconds
            cfg.creative.visual_style = brief.visual_style
            cfg.creative.visual_backend = brief.visual_backend
            cfg.production.renderer = brief.renderer_preference
            _atomic_write_text(
                cfg_path,
                yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False),
            )

        # Register creative artifacts in project_manifest.json
        pm_path = project_dir / PROJECT_MANIFEST_FILENAME
        if pm_path.is_file():
            pm = ProjectManifest.model_validate(json.loads(pm_path.read_text(encoding="utf-8")))
            artifacts = dict(pm.artifacts)
            artifacts.update(
                {
                    "creative_brief_spec": BRIEF_JSON_REL,
                    "creative_research": RESEARCH_JSON_REL,
                    "creative_research_sources": RESEARCH_SOURCES_JSON_REL,
                    "creative_script": SCRIPT_JSON_REL,
                    "creative_storyboard": STORYBOARD_JSON_REL,
                    "creative_production_plan": PRODUCTION_PLAN_JSON_REL,
                    "creative_generation_metadata": GENERATION_META_REL,
                    "narration_script": "audio/narration_script.json",
                    "storyboard": "storyboard/storyboard.json",
                }
            )
            pm = pm.model_copy(
                update={
                    "title": brief.project_title,
                    "updated_at": utc_now(),
                    "artifacts": artifacts,
                }
            )
            _atomic_write_text(pm_path, pm.model_dump_json(indent=2) + "\n")

    def gather_research_sources(
        self,
        *,
        project_dir: Path,
        project_id: str,
        queries: list[str],
        max_results_per_query: int = 4,
    ) -> list[ResearchSource]:
        """Run web search and store deduplicated, sanitized sources without calling an LLM."""
        sources = self.research_engine.gather_sources(
            queries=queries,
            max_results_per_query=max_results_per_query,
        )
        sources_json = json.dumps([s.model_dump(mode="json") for s in sources], indent=2)
        _atomic_write_text(project_dir / RESEARCH_SOURCES_JSON_REL, sources_json + "\n")
        return sources

    @staticmethod
    def compute_word_budget(
        *,
        target_duration_seconds: float,
        voice: str = "en-US-AndrewNeural",
        language: str = "en-US",
        speed: float = 1.05,
        segment_count: int = 4,
        avg_pause_ms: int = 250,
    ) -> WordBudget:
        """Deterministically compute spoken-word budget for a voice and runtime."""
        return calculate_word_budget(
            target_duration_seconds=target_duration_seconds,
            voice=voice,
            language=language,
            speed=speed,
            segment_count=segment_count,
            avg_pause_ms=avg_pause_ms,
        )

    def _persist_and_finalize(
        self,
        *,
        project_dir: Path,
        project_id: str,
        prompt: str,
        brief: CreativeBriefSpec,
        research: ResearchReport,
        script: ScriptPlan,
        storyboard: CreativeStoryboardPlan,
        operator_provider: str,
        operator_model: str,
        research_provider_name: str | None,
        generation_settings: dict[str, Any],
        advance_lifecycle: bool,
        lifecycle_notes: tuple[str, str, str],
    ) -> CreativePipelineResult:
        """Atomically persist all Stage 4 + canonical files, metadata, & advance to human review."""
        existing_meta = self.load_metadata(project_dir, project_id)
        prev_versions = {
            k: v.version for k, v in (existing_meta.artifacts.items() if existing_meta else {})
        }

        def _write_versioned(rel: str, name: str, content: str) -> tuple[str, int]:
            prev_ver = prev_versions.get(name, 0)
            if prev_ver >= 1 and (project_dir / rel).is_file():
                self._archive_if_exists(project_dir, rel, prev_ver)
                ver = prev_ver + 1
            else:
                ver = 1
            _atomic_write_text(project_dir / rel, content)
            return compute_sha256(project_dir / rel), ver

        brief_sha, brief_ver = _write_versioned(
            BRIEF_JSON_REL, "brief", brief.model_dump_json(indent=2) + "\n"
        )
        research_sha, research_ver = _write_versioned(
            RESEARCH_JSON_REL, "research", research.model_dump_json(indent=2) + "\n"
        )
        sources_json = json.dumps([s.model_dump(mode="json") for s in research.sources], indent=2)
        _atomic_write_text(project_dir / RESEARCH_SOURCES_JSON_REL, sources_json + "\n")

        script_sha, script_ver = _write_versioned(
            SCRIPT_JSON_REL, "script", script.model_dump_json(indent=2) + "\n"
        )
        sb_sha, sb_ver = _write_versioned(
            STORYBOARD_JSON_REL, "storyboard", storyboard.model_dump_json(indent=2) + "\n"
        )

        production_plan = self.production_planner.build(
            project_dir=project_dir,
            brief=brief,
            research=research,
            script=script,
            storyboard=storyboard,
        )
        plan_sha, plan_ver = _write_versioned(
            PRODUCTION_PLAN_JSON_REL,
            "production_plan",
            production_plan.model_dump_json(indent=2) + "\n",
        )

        self._write_downstream_canonical_files(
            project_dir=project_dir,
            brief=brief,
            research=research,
            script=script,
            storyboard=storyboard,
        )
        if self.lifecycle_manager is not None:
            self.lifecycle_manager.registry.sync_project_from_disk(project_dir)

        now = utc_now()
        metadata = GenerationMetadata(
            project_id=project_id,
            original_prompt=prompt,
            llm_provider=operator_provider,
            llm_model=operator_model,
            research_provider=research_provider_name,
            prompt_template_version=PROMPT_TEMPLATE_VERSION,
            generation_settings=generation_settings,
            source_urls=[s.url for s in research.sources],
            retrieval_timestamps=[s.retrieved_at for s in research.sources],
            artifacts={
                "brief": ArtifactProvenanceRecord(
                    artifact_name="brief",
                    relative_path=BRIEF_JSON_REL,
                    version=brief_ver,
                    sha256=brief_sha,
                    generated_at=now,
                ),
                "research": ArtifactProvenanceRecord(
                    artifact_name="research",
                    relative_path=RESEARCH_JSON_REL,
                    version=research_ver,
                    sha256=research_sha,
                    input_checksums={"brief": brief_sha},
                    generated_at=now,
                ),
                "script": ArtifactProvenanceRecord(
                    artifact_name="script",
                    relative_path=SCRIPT_JSON_REL,
                    version=script_ver,
                    sha256=script_sha,
                    input_checksums={"brief": brief_sha, "research": research_sha},
                    generated_at=now,
                ),
                "storyboard": ArtifactProvenanceRecord(
                    artifact_name="storyboard",
                    relative_path=STORYBOARD_JSON_REL,
                    version=sb_ver,
                    sha256=sb_sha,
                    input_checksums={"brief": brief_sha, "script": script_sha},
                    generated_at=now,
                ),
                "production_plan": ArtifactProvenanceRecord(
                    artifact_name="production_plan",
                    relative_path=PRODUCTION_PLAN_JSON_REL,
                    version=plan_ver,
                    sha256=plan_sha,
                    input_checksums={
                        "brief": brief_sha,
                        "research": research_sha,
                        "script": script_sha,
                        "storyboard": sb_sha,
                    },
                    generated_at=now,
                ),
            },
            updated_at=now,
        )
        _atomic_write_text(
            project_dir / GENERATION_META_REL,
            metadata.model_dump_json(indent=2) + "\n",
        )

        final_stage = LifecycleStage.DRAFT
        if self.lifecycle_manager is not None:
            current = self.lifecycle_manager.registry.get_project(project_id).lifecycle_status
            final_stage = current
            if advance_lifecycle:
                steps = [
                    (LifecycleStage.DRAFT, LifecycleStage.RESEARCH, lifecycle_notes[0]),
                    (LifecycleStage.RESEARCH, LifecycleStage.SCRIPT, lifecycle_notes[1]),
                    (LifecycleStage.SCRIPT, LifecycleStage.STORYBOARD, lifecycle_notes[2]),
                ]
                for required_from, target_to, note in steps:
                    if final_stage == required_from:
                        manifest = self.lifecycle_manager.transition(
                            project_id=project_id,
                            target_stage=target_to,
                            notes=note,
                        )
                        final_stage = manifest.lifecycle_status

        return CreativePipelineResult(
            project_id=project_id,
            brief=brief,
            research=research,
            script=script,
            storyboard=storyboard,
            production_plan=production_plan,
            metadata=metadata,
            lifecycle_status=final_stage,
        )

    def commit_creative_package(
        self,
        *,
        project_dir: Path,
        project_id: str,
        brief: CreativeBriefSpec,
        script: ScriptPlan,
        storyboard: CreativeStoryboardPlan,
        research: ResearchReport | None = None,
        operator_provider: str = "coding_agent",
        operator_model: str = "agent",
        advance_lifecycle: bool = True,
    ) -> CreativePipelineResult:
        """Deterministically validate and commit coding-agent-authored artifacts (no LLM needed)."""
        cfg_path = project_dir / PROJECT_CONFIG_FILENAME
        canonical_prompt = brief.original_prompt
        if cfg_path.is_file():
            cfg = ProjectConfig.model_validate(yaml.safe_load(cfg_path.read_text(encoding="utf-8")))
            canonical_prompt = cfg.creative.original_prompt

        checked_brief = brief.model_copy(
            update={
                "project_id": project_id,
                "original_prompt": canonical_prompt,
            }
        )

        sources_file = project_dir / RESEARCH_SOURCES_JSON_REL
        stored_sources: list[ResearchSource] = []
        if sources_file.is_file():
            stored_sources = [
                ResearchSource.model_validate(item)
                for item in json.loads(sources_file.read_text(encoding="utf-8"))
            ]

        if research is None:
            checked_research = ResearchReport(
                project_id=project_id,
                research_question=checked_brief.topic,
                research_performed=False,
                search_queries=[],
                sources=[],
                claims=[],
                conflicting_evidence=[],
                unresolved_uncertainties=[
                    "No external research report supplied; factual claims require human verification."
                ],
                summary=f"Agent-authored package for '{checked_brief.topic}' without external search report.",
                retrieved_at=utc_now(),
            )
            research_prov_name = None
        else:
            raw_research = research.model_copy(update={"project_id": project_id})
            baseline_sources = stored_sources if stored_sources else list(raw_research.sources)
            checked_research = verify_research_report(
                report=raw_research,
                retrieved_sources=baseline_sources,
            )
            providers = {s.provider for s in checked_research.sources if s.provider}
            research_prov_name = (
                ",".join(sorted(providers))
                if (checked_research.research_performed and providers)
                else ("agent_research" if checked_research.research_performed else None)
            )

        checked_script = ScriptwritingEngine.validate_plan_timing(
            plan=script.model_copy(update={"project_id": project_id}),
            target_duration_seconds=float(checked_brief.target_duration_seconds),
        )

        v_cfg = VideoConfig(
            width=checked_brief.width,
            height=checked_brief.height,
            fps=checked_brief.fps,
            target_duration=checked_brief.target_duration_seconds,
            minimum_duration=min(30, checked_brief.target_duration_seconds),
            maximum_duration=max(60, checked_brief.target_duration_seconds),
        )
        raw_sb = storyboard.model_copy(
            update={
                "project_id": project_id,
                "fps": checked_brief.fps,
                "total_duration": float(checked_brief.target_duration_seconds),
                "visual_backend": checked_brief.visual_backend,
                "renderer_preference": checked_brief.renderer_preference,
            }
        )
        checked_storyboard = normalize_and_validate_storyboard(
            plan=raw_sb,
            script=checked_script,
            video_config=v_cfg,
            project_dir=project_dir,
        )

        return self._persist_and_finalize(
            project_dir=project_dir,
            project_id=project_id,
            prompt=canonical_prompt,
            brief=checked_brief,
            research=checked_research,
            script=checked_script,
            storyboard=checked_storyboard,
            operator_provider=operator_provider,
            operator_model=operator_model,
            research_provider_name=research_prov_name,
            generation_settings={
                "mode": "agent_assisted",
                "duration_seconds": checked_brief.target_duration_seconds,
                "language": checked_brief.language,
                "visual_style": checked_brief.visual_style.value,
                "renderer_preference": checked_brief.renderer_preference,
                "research_performed": checked_research.research_performed,
                "tts_provider": checked_script.provider.value,
                "tts_voice": checked_script.voice,
                "tts_speed": checked_script.speed,
            },
            advance_lifecycle=advance_lifecycle,
            lifecycle_notes=(
                "Creative brief validated and recorded by operator.",
                "Verified research report recorded.",
                "Agent-authored script, storyboard, and production plan ready for human review.",
            ),
        )

    def run_from_prompt(
        self,
        *,
        project_dir: Path,
        project_id: str,
        prompt: str,
        duration_seconds: int | None = None,
        language: str | None = None,
        style: VisualStyle | None = None,
        renderer_preference: Literal["code_driven", "hyperframes"] | None = None,
        research_enabled: bool | None = None,
        tts_provider: TTSProviderType = TTSProviderType.EDGE_TTS,
        tts_voice: str = "en-US-AndrewNeural",
        tts_speed: float = 1.05,
        advance_lifecycle: bool = True,
    ) -> CreativePipelineResult:
        """Execute the full Stage 4 creative planning pipeline and stop at human review."""
        if (
            self.llm_provider is None
            or self.brief_interpreter is None
            or self.script_engine is None
            or self.storyboard_engine is None
        ):
            raise LLMConfigurationError(
                "An LLM provider must be configured before running the standalone creative pipeline."
            )

        brief, brief_usage = self.brief_interpreter.interpret(
            project_id=project_id,
            prompt=prompt,
            duration_seconds=duration_seconds,
            language=language,
            style=style,
            renderer_preference=renderer_preference,
            research_enabled=research_enabled,
        )
        research, research_usage = self.research_engine.run(brief=brief)
        script, script_usage = self.script_engine.write(
            brief=brief,
            research=research,
            provider=tts_provider,
            voice=tts_voice,
            speed=tts_speed,
        )
        storyboard, sb_usage = self.storyboard_engine.build(
            brief=brief,
            script=script,
        )
        return self._persist_and_finalize(
            project_dir=project_dir,
            project_id=project_id,
            prompt=prompt,
            brief=brief,
            research=research,
            script=script,
            storyboard=storyboard,
            operator_provider=self.llm_provider.name,
            operator_model=self.llm_provider.model,
            research_provider_name=(
                self.search_provider.name
                if (research.research_performed and self.search_provider)
                else None
            ),
            generation_settings={
                "mode": "standalone_llm",
                "duration_seconds": brief.target_duration_seconds,
                "language": brief.language,
                "visual_style": brief.visual_style.value,
                "renderer_preference": brief.renderer_preference,
                "research_performed": research.research_performed,
                "tts_provider": tts_provider.value,
                "tts_voice": tts_voice,
                "usage": {
                    "brief": brief_usage,
                    "research": research_usage,
                    "script": script_usage,
                    "storyboard": sb_usage,
                },
            },
            advance_lifecycle=advance_lifecycle,
            lifecycle_notes=(
                "Stage 4 creative brief interpreted.",
                "Stage 4 evidence-backed research completed.",
                "Stage 4 script, storyboard, and production plan ready for human review.",
            ),
        )

    def check_dependencies(self, *, project_dir: Path, project_id: str) -> GenerationMetadata:
        """Detect on-disk edits to creative artifacts and mark only dependent artifacts stale."""
        meta = self.load_metadata(project_dir, project_id)
        if meta is None:
            raise FileNotFoundError(f"Creative generation metadata missing: {project_dir / GENERATION_META_REL}")

        current_hashes: dict[str, str] = {}
        changed_upstream: list[str] = []
        artifacts = dict(meta.artifacts)

        for name, rel in ARTIFACT_REL_PATHS.items():
            file_path = project_dir / rel
            if file_path.is_file():
                current_hashes[name] = compute_sha256(file_path)
                rec = artifacts.get(name)
                if rec is not None and rec.sha256 != current_hashes[name]:
                    changed_upstream.append(name)
                    artifacts[name] = rec.model_copy(update={"sha256": current_hashes[name]})

        # Mark downstream dependents stale when an upstream checksum differs
        stale_reasons: dict[str, str] = {}
        for upstream in changed_upstream:
            for dep in ARTIFACT_DEPENDENCIES.get(upstream, []):
                stale_reasons[dep] = f"Upstream artifact '{upstream}' modified."

        for art_name, rec in list(artifacts.items()):
            for dep_key, recorded_sha in rec.input_checksums.items():
                if dep_key in current_hashes and current_hashes[dep_key] != recorded_sha:
                    stale_reasons[art_name] = f"Input '{dep_key}' checksum changed."

        for art_name, reason in stale_reasons.items():
            if art_name in artifacts:
                artifacts[art_name] = artifacts[art_name].model_copy(
                    update={"stale": True, "stale_reason": reason}
                )

        updated = meta.model_copy(update={"artifacts": artifacts, "updated_at": utc_now()})
        _atomic_write_text(
            project_dir / GENERATION_META_REL,
            updated.model_dump_json(indent=2) + "\n",
        )
        return updated

    def inspect_bundle(self, *, project_dir: Path, project_id: str) -> CreativeInspectionBundle:
        """Load all Stage 4 creative artifacts and refresh dependency staleness state."""
        meta = self.check_dependencies(project_dir=project_dir, project_id=project_id)

        def _load_opt(rel: str, cls: type[Any]) -> Any:
            p = project_dir / rel
            if not p.is_file():
                return None
            return cls.model_validate(json.loads(p.read_text(encoding="utf-8")))

        return CreativeInspectionBundle(
            project_id=project_id,
            brief=_load_opt(BRIEF_JSON_REL, CreativeBriefSpec),
            research=_load_opt(RESEARCH_JSON_REL, ResearchReport),
            script=_load_opt(SCRIPT_JSON_REL, ScriptPlan),
            storyboard=_load_opt(STORYBOARD_JSON_REL, CreativeStoryboardPlan),
            production_plan=_load_opt(PRODUCTION_PLAN_JSON_REL, ProductionPlan),
            metadata=meta,
        )

    def revise_artifact(
        self,
        *,
        project_dir: Path,
        project_id: str,
        artifact: Literal["brief", "research", "script", "storyboard", "production_plan"],
        updates: dict[str, Any] | None = None,
        new_payload: Any | None = None,
    ) -> GenerationMetadata:
        """Selectively revise one creative artifact, archive prior version, & invalidate dependents."""
        meta = self.check_dependencies(project_dir=project_dir, project_id=project_id)
        rel_path = ARTIFACT_REL_PATHS[artifact]
        target_path = project_dir / rel_path
        rec = meta.artifacts.get(artifact)
        prev_ver = rec.version if rec else 1
        self._archive_if_exists(project_dir, rel_path, prev_ver)

        model_map: dict[str, type[Any]] = {
            "brief": CreativeBriefSpec,
            "research": ResearchReport,
            "script": ScriptPlan,
            "storyboard": CreativeStoryboardPlan,
            "production_plan": ProductionPlan,
        }
        model_cls = model_map[artifact]
        if new_payload is not None:
            model_obj = model_cls.model_validate(new_payload)
        else:
            existing = model_cls.model_validate(json.loads(target_path.read_text(encoding="utf-8")))
            model_obj = existing.model_copy(update=updates or {})
            # Re-validate after update
            model_obj = model_cls.model_validate(model_obj.model_dump(mode="python"))

        _atomic_write_text(target_path, model_obj.model_dump_json(indent=2) + "\n")
        new_sha = compute_sha256(target_path)

        artifacts = dict(meta.artifacts)
        artifacts[artifact] = ArtifactProvenanceRecord(
            artifact_name=artifact,
            relative_path=rel_path,
            version=prev_ver + 1,
            sha256=new_sha,
            input_checksums=rec.input_checksums if rec else {},
            generated_at=utc_now(),
            stale=False,
            stale_reason=None,
        )

        # Selective invalidation: if ONLY renderer_preference changed on brief, only production_plan needs update!
        if artifact == "brief" and updates and set(updates.keys()) == {"renderer_preference"}:
            dependents = ["production_plan"]
        elif artifact == "brief" and updates and set(updates.keys()) <= {
            "visual_direction",
            "visual_style",
            "reference_ids",
            "reference_style_profile_path",
        }:
            dependents = ["storyboard", "production_plan"]
        else:
            dependents = ARTIFACT_DEPENDENCIES.get(artifact, [])

        for dep in dependents:
            if dep in artifacts:
                artifacts[dep] = artifacts[dep].model_copy(
                    update={
                        "stale": True,
                        "stale_reason": f"Upstream '{artifact}' revised to v{prev_ver + 1}.",
                    }
                )

        # Artifacts intentionally exempted from invalidation track the accepted upstream SHA
        dependents_set = set(dependents)
        for art_name, art_rec in list(artifacts.items()):
            if art_name == artifact or art_name in dependents_set:
                continue
            if artifact in art_rec.input_checksums:
                new_inputs = dict(art_rec.input_checksums)
                new_inputs[artifact] = new_sha
                artifacts[art_name] = art_rec.model_copy(update={"input_checksums": new_inputs})

        # Sync canonical Stage 1-3 downstream files if brief/script/storyboard revised
        if artifact == "brief":
            cfg_path = project_dir / PROJECT_CONFIG_FILENAME
            if cfg_path.is_file():
                cfg = ProjectConfig.model_validate(
                    yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
                )
                cfg.project.title = model_obj.project_title
                cfg.video.target_duration = model_obj.target_duration_seconds
                if model_obj.target_duration_seconds < cfg.video.minimum_duration:
                    cfg.video.minimum_duration = model_obj.target_duration_seconds
                cfg.creative.visual_style = model_obj.visual_style
                cfg.production.renderer = model_obj.renderer_preference
                _atomic_write_text(
                    cfg_path,
                    yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False),
                )
            pm_path = project_dir / PROJECT_MANIFEST_FILENAME
            if pm_path.is_file():
                pm = ProjectManifest.model_validate(json.loads(pm_path.read_text(encoding="utf-8")))
                pm = pm.model_copy(update={"title": model_obj.project_title, "updated_at": utc_now()})
                _atomic_write_text(pm_path, pm.model_dump_json(indent=2) + "\n")
        elif artifact == "script":
            _atomic_write_text(
                project_dir / "audio" / "narration_script.json",
                model_obj.to_narration_script().model_dump_json(indent=2) + "\n",
            )
        elif artifact == "storyboard":
            _atomic_write_text(
                project_dir / "storyboard" / "storyboard.json",
                model_obj.to_stage2_storyboard().model_dump_json(indent=2) + "\n",
            )

        updated_meta = meta.model_copy(update={"artifacts": artifacts, "updated_at": utc_now()})
        _atomic_write_text(
            project_dir / GENERATION_META_REL,
            updated_meta.model_dump_json(indent=2) + "\n",
        )
        return updated_meta
