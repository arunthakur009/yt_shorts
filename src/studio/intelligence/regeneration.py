"""Deterministic dependency-aware regeneration planner, contracts, and atomic coordinator."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from studio.config import PROJECT_CONFIG_FILENAME, PROJECT_MANIFEST_FILENAME
from studio.intelligence.engine import (
    ARTIFACT_DEPENDENCIES,
    ARTIFACT_REL_PATHS,
    GENERATION_META_REL,
    PRODUCTION_PLAN_JSON_REL,
    REFERENCE_PROFILE_JSON_REL,
    RESEARCH_SOURCES_JSON_REL,
    CreativeIntelligenceEngine,
    _atomic_write_text,
)
from studio.intelligence.models import (
    ArtifactAuthoringContract,
    ArtifactFreshness,
    ArtifactName,
    ArtifactNodeStatus,
    ArtifactProvenanceRecord,
    CreativeBriefSpec,
    CreativeStoryboardPlan,
    GenerationMetadata,
    ProductionPlan,
    RegenerationOutcome,
    RegenerationPlan,
    RegenerationStep,
    ResearchReport,
    ResearchSource,
    ScriptPlan,
)
from studio.intelligence.planning import ProductionPlanner
from studio.intelligence.research import verify_research_report
from studio.intelligence.scripting import (
    ScriptDurationExceededError,
    ScriptwritingEngine,
    calculate_word_budget,
)
from studio.intelligence.storyboarding import (
    StoryboardPlanningError,
    normalize_and_validate_storyboard,
)
from studio.lifecycle import LifecycleManager
from studio.publishing.approvals import compute_sha256
from studio.references import ReferenceAnalysisStatus, ReferenceLibrary, ReferenceStyleProfile
from studio.rendering.assets import AssetResolver
from studio.schemas import (
    LifecycleStage,
    ProjectConfig,
    SceneType,
    VideoConfig,
    utc_now,
)

ARTIFACT_ORDER: tuple[ArtifactName, ...] = (
    "brief",
    "research",
    "script",
    "storyboard",
    "production_plan",
)

ARTIFACT_UPSTREAMS: dict[ArtifactName, tuple[ArtifactName, ...]] = {
    "brief": (),
    "research": ("brief",),
    "script": ("brief", "research"),
    "storyboard": ("brief", "script"),
    "production_plan": ("brief", "research", "script", "storyboard"),
}

_MODEL_MAP: dict[ArtifactName, type[Any]] = {
    "brief": CreativeBriefSpec,
    "research": ResearchReport,
    "script": ScriptPlan,
    "storyboard": CreativeStoryboardPlan,
    "production_plan": ProductionPlan,
}

_VALIDATION_RULES: dict[ArtifactName, list[str]] = {
    "brief": [
        "Preserve original_prompt verbatim from project.yaml.",
        "Target duration must stay within 10-60 seconds, 9:16 portrait aspect ratio.",
    ],
    "research": [
        "Cite only retrieved source_ids when research_performed is true; unretrieved URLs are stripped.",
        "Claims without supporting retrieved source_ids are downgraded to 'unverified'.",
    ],
    "script": [
        "Must stay within voice-calibrated WordBudget (no silent truncation allowed).",
        "Unique segment IDs convertible to Stage 3 NarrationScript.",
    ],
    "storyboard": [
        "Sequential order, unique scene_ids, contiguous start_times summing to target duration.",
        "Every script scene_id reference must exist; asset_refs must stay inside project_dir.",
        "Must validate against Stage 2 Storyboard and TimelineCalculator.",
    ],
    "production_plan": [
        "Must match brief renderer_preference, dimensions, fps, and storyboard scene_renderer_map.",
        "May be computed deterministically from fresh upstreams via ProductionPlanner.",
    ],
}


class RegenerationError(Exception):
    """Base error for Stage 4.2 regeneration planning and coordination."""


class MissingCreativeMetadataError(RegenerationError):
    """Raised when creative/generation_metadata.json does not exist for a project."""


class MissingDraftsError(RegenerationError):
    """Raised when regeneration is needed but no required drafts (or --auto-plan) were supplied."""

    def __init__(self, message: str, *, plan: RegenerationPlan) -> None:
        super().__init__(message)
        self.plan = plan


class ValidationFailureError(RegenerationError):
    """Raised when existing artifacts or submitted drafts fail deterministic validation."""


class StaleDependencyConflictError(RegenerationError):
    """Raised when drafts target outdated dependency hashes or skip stale/missing upstreams."""


def _compute_plan_id(
    project_id: str,
    versions: dict[str, int],
    hashes: dict[str, str],
    statuses: dict[ArtifactName, ArtifactFreshness],
) -> str:
    payload = json.dumps(
        {
            "project_id": project_id,
            "versions": versions,
            "hashes": hashes,
            "statuses": statuses,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class RegenerationCoordinator:
    """Deterministic dependency analyzer, authoring-contract builder, and atomic coordinator."""

    def __init__(
        self,
        *,
        lifecycle_manager: LifecycleManager | None = None,
        references_dir: Path | None = None,
    ) -> None:
        self.lifecycle_manager = lifecycle_manager
        self.references_dir = references_dir.resolve() if references_dir is not None else None
        self.production_planner = ProductionPlanner()

    @staticmethod
    def _load_metadata(project_dir: Path, project_id: str) -> GenerationMetadata:
        meta = CreativeIntelligenceEngine.load_metadata(project_dir, project_id)
        if meta is None:
            raise MissingCreativeMetadataError(
                f"Creative generation metadata missing for '{project_id}': "
                f"{project_dir / GENERATION_META_REL}"
            )
        return meta

    @staticmethod
    def _load_artifact_dict(project_dir: Path, artifact: ArtifactName) -> dict[str, Any] | None:
        path = project_dir / ARTIFACT_REL_PATHS[artifact]
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _read_original_prompt(project_dir: Path, meta: GenerationMetadata) -> str:
        cfg_path = project_dir / PROJECT_CONFIG_FILENAME
        if cfg_path.is_file():
            cfg = ProjectConfig.model_validate(yaml.safe_load(cfg_path.read_text(encoding="utf-8")))
            return cfg.creative.original_prompt
        return meta.original_prompt

    def analyze(self, *, project_dir: Path, project_id: str) -> tuple[GenerationMetadata, RegenerationPlan]:
        """Compute deterministic artifact freshness and minimal regeneration plan without mutating disk."""
        meta = self._load_metadata(project_dir, project_id)

        disk_hashes: dict[str, str] = {}
        on_disk_changed: list[ArtifactName] = []
        missing_artifacts: list[ArtifactName] = []

        for name in ARTIFACT_ORDER:
            path = project_dir / ARTIFACT_REL_PATHS[name]
            if not path.is_file():
                missing_artifacts.append(name)
                continue
            sha = compute_sha256(path)
            disk_hashes[name] = sha
            rec = meta.artifacts.get(name)
            if rec is None or rec.sha256 != sha:
                on_disk_changed.append(name)

        stale_reasons: dict[ArtifactName, str] = {}
        changed_upstreams: dict[ArtifactName, set[ArtifactName]] = {name: set() for name in ARTIFACT_ORDER}

        # 1. Propagate direct on-disk edits downstream along the single-source DAG
        for upstream in on_disk_changed:
            if upstream not in ARTIFACT_ORDER:
                continue
            for dep in ARTIFACT_DEPENDENCIES.get(upstream, []):
                dep_name: ArtifactName = dep  # type: ignore[assignment]
                if dep_name not in missing_artifacts:
                    stale_reasons[dep_name] = f"Upstream artifact '{upstream}' modified on disk."
                    changed_upstreams[dep_name].add(upstream)

        # 2. Detect missing upstreams blocking/invalidating existing downstream artifacts
        for missing in missing_artifacts:
            for dep in ARTIFACT_DEPENDENCIES.get(missing, []):
                dep_name = dep  # type: ignore[assignment]
                if dep_name not in missing_artifacts:
                    stale_reasons.setdefault(
                        dep_name, f"Required upstream artifact '{missing}' is missing."
                    )
                    changed_upstreams[dep_name].add(missing)

        # 3. Respect recorded staleness and input_checksum mismatches from metadata
        for name in ARTIFACT_ORDER:
            if name in missing_artifacts:
                continue
            rec = meta.artifacts.get(name)
            if rec is None:
                stale_reasons.setdefault(name, f"Artifact '{name}' has no provenance record.")
                continue
            if rec.stale:
                stale_reasons.setdefault(name, rec.stale_reason or f"Artifact '{name}' marked stale.")
            for up in ARTIFACT_UPSTREAMS[name]:
                recorded_sha = rec.input_checksums.get(up)
                live_sha = disk_hashes.get(up)
                if recorded_sha is not None and live_sha is not None and recorded_sha != live_sha:
                    stale_reasons.setdefault(name, f"Input '{up}' checksum changed.")
                    changed_upstreams[name].add(up)

        # 4. Detect reference profile / reference analysis changes selectively (never invalidates research!)
        ref_profile_path = project_dir / REFERENCE_PROFILE_JSON_REL
        if ref_profile_path.is_file():
            ref_profile = ReferenceStyleProfile.model_validate(
                json.loads(ref_profile_path.read_text(encoding="utf-8"))
            )
            ref_changed_reasons: list[str] = []
            for rid, recorded_sha in ref_profile.reference_analysis_hashes.items():
                if meta.reference_analysis_hashes.get(rid) != recorded_sha:
                    ref_changed_reasons.append(f"Reference '{rid}' profile analysis changed.")
                elif self.references_dir is not None:
                    try:
                        lib = ReferenceLibrary(references_dir=self.references_dir)
                        entry = lib.inspect_reference(rid)
                        if entry.analysis_status == ReferenceAnalysisStatus.STALE:
                            ref_changed_reasons.append(
                                f"Source media for reference '{rid}' changed; analysis is stale."
                            )
                        elif entry.analysis_sha256 and entry.analysis_sha256 != recorded_sha:
                            ref_changed_reasons.append(
                                f"Analysis report for reference '{rid}' was re-run."
                            )
                    except Exception:
                        pass

            if ref_changed_reasons:
                msg = "; ".join(ref_changed_reasons)
                ref_targets: list[ArtifactName] = (
                    ["script", "storyboard", "production_plan"]
                    if ref_profile.affects_script
                    else ["storyboard", "production_plan"]
                )
                for tgt in ref_targets:
                    if tgt not in missing_artifacts:
                        stale_reasons.setdefault(tgt, msg)

        # 5. Ensure transitive consistency: if a direct parent is stale, children are stale unless
        #    selective invalidation explicitly kept them fresh against current hashes
        for name in ARTIFACT_ORDER:
            if name in missing_artifacts or name in stale_reasons:
                continue
            for up in ARTIFACT_UPSTREAMS[name]:
                if up in stale_reasons and not changed_upstreams[up]:
                    # Wait: only propagate if input checksum doesn't already match live upstream
                    rec = meta.artifacts.get(name)
                    if rec and rec.input_checksums.get(up) != disk_hashes.get(up):
                        stale_reasons[name] = f"Upstream artifact '{up}' is stale."
                        changed_upstreams[name].add(up)

        fresh_artifacts: list[ArtifactName] = []
        stale_artifacts: list[ArtifactName] = []
        artifact_states: dict[ArtifactName, ArtifactNodeStatus] = {}
        current_versions: dict[str, int] = {}

        for name in ARTIFACT_ORDER:
            rec = meta.artifacts.get(name)
            if rec is not None:
                current_versions[name] = rec.version
            expected_inputs = {
                up: disk_hashes[up] for up in ARTIFACT_UPSTREAMS[name] if up in disk_hashes
            }
            if name in missing_artifacts:
                status: ArtifactFreshness = "missing"
                reason: str | None = f"Missing expected file '{ARTIFACT_REL_PATHS[name]}'."
            elif name in stale_reasons:
                status = "stale"
                reason = stale_reasons[name]
                stale_artifacts.append(name)
            else:
                status = "fresh"
                reason = None
                fresh_artifacts.append(name)

            artifact_states[name] = ArtifactNodeStatus(
                artifact_name=name,
                relative_path=ARTIFACT_REL_PATHS[name],
                version=rec.version if rec else None,
                sha256=disk_hashes.get(name),
                status=status,
                stale_reason=reason,
                changed_upstream_dependencies=sorted(
                    changed_upstreams[name],
                    key=lambda x: ARTIFACT_ORDER.index(x),
                ),
                recorded_input_checksums=dict(rec.input_checksums) if rec else {},
                expected_input_checksums=expected_inputs,
            )

        # Build minimal regeneration sequence strictly in dependency topological order
        regeneration_sequence: list[RegenerationStep] = []
        blocking_reasons: list[str] = []
        for name in ARTIFACT_ORDER:
            node = artifact_states[name]
            if node.status == "fresh":
                continue
            missing_reqs = [
                up for up in ARTIFACT_UPSTREAMS[name] if artifact_states[up].status == "missing"
            ]
            if missing_reqs:
                blocking_reasons.append(
                    f"Artifact '{name}' requires missing upstream(s): {', '.join(missing_reqs)}."
                )
            regeneration_sequence.append(
                RegenerationStep(
                    order=len(regeneration_sequence) + 1,
                    artifact=name,
                    reason=node.stale_reason or f"Artifact '{name}' is {node.status}.",
                    changed_upstreams=node.changed_upstream_dependencies,
                    required_inputs=list(ARTIFACT_UPSTREAMS[name]),
                    expected_output_path=ARTIFACT_REL_PATHS[name],
                    validation_checks=_VALIDATION_RULES[name],
                    deterministically_computable=(name == "production_plan"),
                )
            )

        blocked = bool(blocking_reasons)
        ready_for_human_review = not stale_artifacts and not missing_artifacts
        statuses_map: dict[ArtifactName, ArtifactFreshness] = {
            n: artifact_states[n].status for n in ARTIFACT_ORDER
        }
        plan_id = _compute_plan_id(project_id, current_versions, disk_hashes, statuses_map)

        if ready_for_human_review:
            summary = "All creative artifacts are fresh and coherent; ready for human review."
        else:
            targets = ", ".join(s.artifact for s in regeneration_sequence)
            summary = (
                f"Minimal regeneration required for {len(regeneration_sequence)} artifact(s) "
                f"in order: {targets}."
            )

        plan = RegenerationPlan(
            project_id=project_id,
            plan_id=plan_id,
            current_versions=current_versions,
            current_hashes=disk_hashes,
            artifact_states=artifact_states,
            fresh_artifacts=fresh_artifacts,
            stale_artifacts=stale_artifacts,
            missing_artifacts=missing_artifacts,
            stale_reasons={k: v for k, v in stale_reasons.items()},
            changed_upstream_dependencies={
                k: artifact_states[k].changed_upstream_dependencies
                for k in ARTIFACT_ORDER
                if artifact_states[k].changed_upstream_dependencies
            },
            regeneration_sequence=regeneration_sequence,
            blocked=blocked,
            blocking_reasons=blocking_reasons,
            ready_for_human_review=ready_for_human_review,
            summary=summary,
        )
        return meta, plan

    def build_contract(
        self,
        *,
        project_dir: Path,
        project_id: str,
        artifact: ArtifactName,
    ) -> ArtifactAuthoringContract:
        """Build a scoped, machine-readable authoring contract for one creative artifact."""
        meta, plan = self.analyze(project_dir=project_dir, project_id=project_id)
        node = plan.artifact_states[artifact]
        original_prompt = self._read_original_prompt(project_dir, meta)

        upstream_artifacts: dict[str, dict[str, Any]] = {}
        dep_hashes: dict[str, str] = {}
        for up in ARTIFACT_UPSTREAMS[artifact]:
            data = self._load_artifact_dict(project_dir, up)
            if data is not None:
                upstream_artifacts[up] = data
            if up in plan.current_hashes:
                dep_hashes[up] = plan.current_hashes[up]

        current_data = self._load_artifact_dict(project_dir, artifact)
        constraints: dict[str, Any] = {"original_prompt": original_prompt}

        ref_profile_path = project_dir / REFERENCE_PROFILE_JSON_REL
        if ref_profile_path.is_file():
            ref_profile = ReferenceStyleProfile.model_validate(
                json.loads(ref_profile_path.read_text(encoding="utf-8"))
            )
            if artifact in ("brief", "storyboard", "production_plan") or (
                artifact == "script" and ref_profile.affects_script
            ):
                constraints["reference_profile"] = ref_profile.model_dump(mode="json")

        brief_dict = upstream_artifacts.get("brief") or (current_data if artifact == "brief" else None)
        if brief_dict is not None:
            constraints["brief"] = {
                "project_title": brief_dict.get("project_title"),
                "target_duration_seconds": brief_dict.get("target_duration_seconds"),
                "fps": brief_dict.get("fps"),
                "aspect_ratio": brief_dict.get("aspect_ratio"),
                "width": brief_dict.get("width"),
                "height": brief_dict.get("height"),
                "language": brief_dict.get("language"),
                "visual_style": brief_dict.get("visual_style"),
                "renderer_preference": brief_dict.get("renderer_preference"),
                "visual_direction": brief_dict.get("visual_direction"),
            }

        if artifact == "research":
            sources_path = project_dir / RESEARCH_SOURCES_JSON_REL
            if sources_path.is_file():
                constraints["retrieved_sources"] = json.loads(sources_path.read_text(encoding="utf-8"))

        if artifact == "script":
            dur = float((brief_dict or {}).get("target_duration_seconds", 30))
            lang = str((brief_dict or {}).get("language", "en-US"))
            tts_cfg = meta.generation_settings
            voice = str(tts_cfg.get("tts_voice", "en-US-AndrewNeural"))
            speed = float(tts_cfg.get("tts_speed", 1.05))
            cur_segs = len((current_data or {}).get("segments", [])) or 4
            budget = calculate_word_budget(
                target_duration_seconds=dur,
                voice=voice,
                language=lang,
                speed=speed,
                segment_count=cur_segs,
            )
            constraints["word_budget"] = budget.model_dump(mode="json")
            res_dict = upstream_artifacts.get("research", {})
            constraints["research_claims"] = res_dict.get("claims", [])
            constraints["unresolved_uncertainties"] = res_dict.get("unresolved_uncertainties", [])

        if artifact == "storyboard":
            constraints["supported_scene_types"] = [st.value for st in SceneType]
            scr_dict = upstream_artifacts.get("script", {})
            constraints["script_segments"] = [
                {
                    "id": s.get("id"),
                    "scene_id": s.get("scene_id"),
                    "role": s.get("role"),
                    "estimated_duration_seconds": s.get("estimated_duration_seconds"),
                    "text": s.get("text"),
                }
                for s in scr_dict.get("segments", [])
            ]

        if artifact == "production_plan":
            sb_dict = upstream_artifacts.get("storyboard", {})
            constraints["storyboard_scenes"] = [
                {"scene_id": s.get("scene_id"), "scene_type": s.get("scene_type"), "duration": s.get("duration")}
                for s in sb_dict.get("scenes", [])
            ]
            manifest = AssetResolver.load_manifest(project_dir, project_id)
            constraints["registered_assets"] = [
                {"asset_id": a.asset_id, "relative_path": a.relative_path, "asset_type": a.asset_type.value}
                for a in manifest.assets
            ]
            constraints["deterministically_computable"] = True

        model_cls = _MODEL_MAP[artifact]
        return ArtifactAuthoringContract(
            project_id=project_id,
            artifact_name=artifact,
            current_version=node.version,
            current_status=node.status,
            stale_reason=node.stale_reason,
            expected_file_path=ARTIFACT_REL_PATHS[artifact],
            original_prompt=original_prompt,
            current_artifact=current_data,
            dependency_hashes=dep_hashes,
            upstream_artifacts=upstream_artifacts,
            constraints=constraints,
            validation_requirements=_VALIDATION_RULES[artifact],
            downstream_dependents_on_change=[
                d for d in ARTIFACT_DEPENDENCIES[artifact]  # type: ignore[misc]
            ],
            output_json_schema=model_cls.model_json_schema(),
        )

    def _validate_candidate(
        self,
        *,
        project_dir: Path,
        project_id: str,
        artifact: ArtifactName,
        raw_payload: dict[str, Any],
        effective_models: dict[ArtifactName, Any],
        original_prompt: str,
    ) -> Any:
        model_cls = _MODEL_MAP[artifact]
        try:
            obj = model_cls.model_validate(raw_payload)
        except ValidationError as exc:
            raise ValidationFailureError(f"Schema validation failed for '{artifact}': {exc}") from exc

        obj = obj.model_copy(update={"project_id": project_id})

        if artifact == "brief":
            if obj.original_prompt != original_prompt:
                obj = obj.model_copy(update={"original_prompt": original_prompt})
            return obj

        if artifact == "research":
            sources_path = project_dir / RESEARCH_SOURCES_JSON_REL
            if sources_path.is_file():
                stored_sources = [
                    ResearchSource.model_validate(item)
                    for item in json.loads(sources_path.read_text(encoding="utf-8"))
                ]
            else:
                stored_sources = list(obj.sources)
            return verify_research_report(report=obj, retrieved_sources=stored_sources)

        if artifact == "script":
            brief: CreativeBriefSpec = effective_models["brief"]
            try:
                return ScriptwritingEngine.validate_plan_timing(
                    plan=obj,
                    target_duration_seconds=float(brief.target_duration_seconds),
                )
            except (ScriptDurationExceededError, ValueError) as exc:
                raise ValidationFailureError(f"Script timing validation failed: {exc}") from exc

        if artifact == "storyboard":
            brief = effective_models["brief"]
            script: ScriptPlan = effective_models["script"]
            v_cfg = VideoConfig(
                width=brief.width,
                height=brief.height,
                fps=brief.fps,
                target_duration=brief.target_duration_seconds,
                minimum_duration=min(30, brief.target_duration_seconds),
                maximum_duration=max(60, brief.target_duration_seconds),
            )
            raw_sb = obj.model_copy(
                update={
                    "fps": brief.fps,
                    "total_duration": float(brief.target_duration_seconds),
                    "visual_backend": brief.visual_backend,
                    "renderer_preference": brief.renderer_preference,
                }
            )
            try:
                return normalize_and_validate_storyboard(
                    plan=raw_sb,
                    script=script,
                    video_config=v_cfg,
                    project_dir=project_dir,
                )
            except (StoryboardPlanningError, ValueError) as exc:
                raise ValidationFailureError(f"Storyboard validation failed: {exc}") from exc

        if artifact == "production_plan":
            brief = effective_models["brief"]
            sb: CreativeStoryboardPlan = effective_models["storyboard"]
            if obj.render_backend != brief.renderer_preference:
                raise ValidationFailureError(
                    f"ProductionPlan render_backend '{obj.render_backend}' does not match "
                    f"brief.renderer_preference '{brief.renderer_preference}'."
                )
            sb_scene_ids = {s.scene_id for s in sb.scenes}
            if set(obj.scene_renderer_map.keys()) != sb_scene_ids:
                raise ValidationFailureError(
                    "ProductionPlan scene_renderer_map keys must match storyboard scene_ids."
                )
            return obj

        raise ValidationFailureError(f"Unsupported artifact '{artifact}'.")

    def validate_on_disk(self, *, project_dir: Path, project_id: str) -> list[str]:
        """Validate schemas of all present artifacts and cross-artifact checks for fresh nodes."""
        meta, plan = self.analyze(project_dir=project_dir, project_id=project_id)
        original_prompt = self._read_original_prompt(project_dir, meta)
        errors: list[str] = []
        loaded: dict[ArtifactName, Any] = {}

        for name in ARTIFACT_ORDER:
            raw = self._load_artifact_dict(project_dir, name)
            if raw is None:
                continue
            # Always validate JSON schema structure on disk
            try:
                model_obj = _MODEL_MAP[name].model_validate(raw)
            except ValidationError as exc:
                errors.append(f"Schema validation failed for '{name}': {exc}")
                continue

            # For fresh artifacts with fresh upstreams, enforce full cross-artifact checks
            node = plan.artifact_states[name]
            upstreams_fresh = all(
                up in loaded and plan.artifact_states[up].status == "fresh"
                for up in ARTIFACT_UPSTREAMS[name]
            )
            if node.status == "fresh" and (not ARTIFACT_UPSTREAMS[name] or upstreams_fresh):
                try:
                    loaded[name] = self._validate_candidate(
                        project_dir=project_dir,
                        project_id=project_id,
                        artifact=name,
                        raw_payload=raw,
                        effective_models=loaded,
                        original_prompt=original_prompt,
                    )
                except ValidationFailureError as exc:
                    errors.append(str(exc))
            else:
                loaded[name] = model_obj

        return errors

    def regenerate(
        self,
        *,
        project_dir: Path,
        project_id: str,
        drafts: dict[ArtifactName, dict[str, Any]] | None = None,
        expected_hashes: dict[str, str] | None = None,
        auto_plan: bool = False,
        check_only: bool = False,
        operator_provider: str = "coding_agent",
        operator_model: str = "agent",
    ) -> RegenerationOutcome:
        """Coordinate deterministic validation, atomic multi-artifact commit, and plan recalculation."""
        meta, plan = self.analyze(project_dir=project_dir, project_id=project_id)

        if check_only:
            disk_errors = self.validate_on_disk(project_dir=project_dir, project_id=project_id)
            if disk_errors:
                raise ValidationFailureError("; ".join(disk_errors))
            return RegenerationOutcome(
                project_id=project_id,
                status="check_only",
                dry_run=True,
                committed_artifacts=[],
                preserved_fresh_artifacts=list(plan.fresh_artifacts),
                plan=plan,
            )

        submitted = dict(drafts or {})
        if not submitted and not auto_plan and not plan.regeneration_sequence:
            return RegenerationOutcome(
                project_id=project_id,
                status="coherent",
                dry_run=False,
                committed_artifacts=[],
                preserved_fresh_artifacts=list(plan.fresh_artifacts),
                plan=plan,
            )

        if not submitted and plan.regeneration_sequence:
            only_plan_stale = [s.artifact for s in plan.regeneration_sequence] == ["production_plan"]
            if not (auto_plan and only_plan_stale and not plan.blocked):
                needed = ", ".join(s.artifact for s in plan.regeneration_sequence)
                raise MissingDraftsError(
                    f"Regeneration required for [{needed}], but no drafts were provided.",
                    plan=plan,
                )

        # 1. Check caller's expected upstream hashes (optimistic concurrency protection)
        for art_key, expected_sha in (expected_hashes or {}).items():
            actual_sha = plan.current_hashes.get(art_key)
            if actual_sha != expected_sha:
                raise StaleDependencyConflictError(
                    f"Stale dependency conflict for '{art_key}': contract hash "
                    f"{expected_sha[:12]} != current disk hash "
                    f"{actual_sha[:12] if actual_sha else 'missing'}."
                )

        # 2. Verify all required upstreams for submitted drafts will be fresh (or included in batch)
        for target in ARTIFACT_ORDER:
            if target not in submitted:
                continue
            for up in ARTIFACT_UPSTREAMS[target]:
                if up in submitted:
                    continue
                up_status = plan.artifact_states[up].status
                if up_status != "fresh":
                    raise StaleDependencyConflictError(
                        f"Cannot commit '{target}' while required upstream '{up}' is {up_status}. "
                        f"Regenerate '{up}' first or submit both atomically."
                    )

        # 3. Validate ALL drafts in memory BEFORE writing anything to disk
        original_prompt = self._read_original_prompt(project_dir, meta)
        effective_models: dict[ArtifactName, Any] = {}
        validated_drafts: dict[ArtifactName, Any] = {}

        for name in ARTIFACT_ORDER:
            if name in submitted:
                validated = self._validate_candidate(
                    project_dir=project_dir,
                    project_id=project_id,
                    artifact=name,
                    raw_payload=submitted[name],
                    effective_models=effective_models,
                    original_prompt=original_prompt,
                )
                validated_drafts[name] = validated
                effective_models[name] = validated
            else:
                raw_existing = self._load_artifact_dict(project_dir, name)
                if raw_existing is not None:
                    effective_models[name] = _MODEL_MAP[name].model_validate(raw_existing)

        # Deterministic auto_plan when opted-in and all 4 upstream nodes are coherent
        if (
            auto_plan
            and "production_plan" not in validated_drafts
            and all(n in effective_models for n in ("brief", "research", "script", "storyboard"))
            and all(
                n in validated_drafts or plan.artifact_states[n].status == "fresh"
                for n in ("brief", "research", "script", "storyboard")
            )
            and (
                plan.artifact_states["production_plan"].status != "fresh"
                or any(n in validated_drafts for n in ("brief", "research", "script", "storyboard"))
            )
        ):
            computed_plan = self.production_planner.build(
                project_dir=project_dir,
                brief=effective_models["brief"],
                research=effective_models["research"],
                script=effective_models["script"],
                storyboard=effective_models["storyboard"],
            )
            validated_drafts["production_plan"] = computed_plan
            effective_models["production_plan"] = computed_plan

        if not validated_drafts:
            needed = ", ".join(s.artifact for s in plan.regeneration_sequence)
            raise MissingDraftsError(
                f"Cannot auto-compute remaining artifacts [{needed}]; please submit drafts.",
                plan=plan,
            )

        # 4. Snapshot disk state for rollback before performing atomic writes
        tracked_rel_paths = [
            *ARTIFACT_REL_PATHS.values(),
            RESEARCH_SOURCES_JSON_REL,
            GENERATION_META_REL,
            PROJECT_CONFIG_FILENAME,
            PROJECT_MANIFEST_FILENAME,
            "brief/creative_brief.json",
            "research/research_report.md",
            "script/script.md",
            "audio/narration_script.json",
            "storyboard/storyboard.json",
        ]
        snapshots: dict[Path, bytes | None] = {}
        for rel in tracked_rel_paths:
            p = project_dir / rel
            snapshots[p] = p.read_bytes() if p.is_file() else None
        history_dir = project_dir / "creative" / "history"
        existing_history = set(history_dir.iterdir()) if history_dir.is_dir() else set()

        committed_order = [n for n in ARTIFACT_ORDER if n in validated_drafts]
        preserved_fresh = [
            n
            for n in ARTIFACT_ORDER
            if n not in validated_drafts and plan.artifact_states[n].status == "fresh"
        ]

        try:
            artifacts_meta = dict(meta.artifacts)
            now = utc_now()

            # Write only regenerated artifacts, archive old versions, update hashes
            for name in committed_order:
                rel = ARTIFACT_REL_PATHS[name]
                old_rec = artifacts_meta.get(name)
                old_ver = old_rec.version if old_rec else 0
                if old_ver >= 1 and (project_dir / rel).is_file():
                    CreativeIntelligenceEngine._archive_if_exists(project_dir, rel, old_ver)
                    new_ver = old_ver + 1
                else:
                    new_ver = 1

                model_obj = validated_drafts[name]
                _atomic_write_text(project_dir / rel, model_obj.model_dump_json(indent=2) + "\n")
                new_sha = compute_sha256(project_dir / rel)
                if name == "research":
                    sources_json = json.dumps(
                        [s.model_dump(mode="json") for s in model_obj.sources],
                        indent=2,
                    )
                    _atomic_write_text(project_dir / RESEARCH_SOURCES_JSON_REL, sources_json + "\n")

                # Recompute live input checksums using current disk hashes
                current_disk = {
                    n: compute_sha256(project_dir / ARTIFACT_REL_PATHS[n])
                    for n in ARTIFACT_ORDER
                    if (project_dir / ARTIFACT_REL_PATHS[n]).is_file()
                }
                input_shas = {
                    up: current_disk[up] for up in ARTIFACT_UPSTREAMS[name] if up in current_disk
                }
                artifacts_meta[name] = ArtifactProvenanceRecord(
                    artifact_name=name,
                    relative_path=rel,
                    version=new_ver,
                    sha256=new_sha,
                    input_checksums=input_shas,
                    generated_at=now,
                    stale=False,
                    stale_reason=None,
                )

            # Mark transitive dependents NOT in committed_order stale if any of their upstreams changed
            committed_set = set(committed_order)
            for dep in ARTIFACT_ORDER:
                if dep in committed_set:
                    continue
                old_dep_rec = artifacts_meta.get(dep)
                if old_dep_rec is None:
                    continue
                dirty_ups = [u for u in ARTIFACT_UPSTREAMS[dep] if u in committed_set]
                if dirty_ups:
                    artifacts_meta[dep] = old_dep_rec.model_copy(
                        update={
                            "stale": True,
                            "stale_reason": (
                                f"Upstream '{dirty_ups[0]}' regenerated to "
                                f"v{artifacts_meta[dirty_ups[0]].version}."
                            ),
                        }
                    )

            # Update canonical Stage 1-3 files only when relevant artifacts changed and prerequisites exist
            if all(n in effective_models for n in ("brief", "research", "script", "storyboard")) and any(
                n in committed_set for n in ("brief", "research", "script", "storyboard")
            ):
                CreativeIntelligenceEngine._write_downstream_canonical_files(
                    project_dir=project_dir,
                    brief=effective_models["brief"],
                    research=effective_models["research"],
                    script=effective_models["script"],
                    storyboard=effective_models["storyboard"],
                )
            else:
                if "script" in committed_set and "script" in effective_models:
                    _atomic_write_text(
                        project_dir / "audio" / "narration_script.json",
                        effective_models["script"].to_narration_script().model_dump_json(indent=2)
                        + "\n",
                    )
                if "storyboard" in committed_set and "storyboard" in effective_models:
                    _atomic_write_text(
                        project_dir / "storyboard" / "storyboard.json",
                        effective_models["storyboard"].to_stage2_storyboard().model_dump_json(indent=2)
                        + "\n",
                    )

            res_obj: ResearchReport | None = effective_models.get("research")
            ref_hashes_updated = dict(meta.reference_analysis_hashes)
            ref_profile_path = project_dir / REFERENCE_PROFILE_JSON_REL
            if ref_profile_path.is_file() and (
                "storyboard" in committed_set or "production_plan" in committed_set
            ):
                rp = ReferenceStyleProfile.model_validate(
                    json.loads(ref_profile_path.read_text(encoding="utf-8"))
                )
                ref_hashes_updated = dict(rp.reference_analysis_hashes)
                if self.references_dir is not None:
                    try:
                        lib = ReferenceLibrary(references_dir=self.references_dir)
                        for rid in rp.reference_ids:
                            ent = lib.inspect_reference(rid)
                            if ent.analysis_sha256:
                                ref_hashes_updated[rid] = ent.analysis_sha256
                    except Exception:
                        pass

            updated_meta = meta.model_copy(
                update={
                    "llm_provider": operator_provider,
                    "llm_model": operator_model,
                    "source_urls": [s.url for s in res_obj.sources] if res_obj else meta.source_urls,
                    "retrieval_timestamps": (
                        [s.retrieved_at for s in res_obj.sources]
                        if res_obj
                        else meta.retrieval_timestamps
                    ),
                    "reference_analysis_hashes": ref_hashes_updated,
                    "artifacts": artifacts_meta,
                    "updated_at": now,
                }
            )
            _atomic_write_text(
                project_dir / GENERATION_META_REL,
                updated_meta.model_dump_json(indent=2) + "\n",
            )

            # Sync registry & keep human-review pause safely at storyboard if in review/earlier
            if self.lifecycle_manager is not None:
                self.lifecycle_manager.registry.sync_project_from_disk(project_dir)

            _, updated_plan = self.analyze(project_dir=project_dir, project_id=project_id)

            # If a production_plan exists and downstream remained stale, ensure ready_for_human_review=False
            if (
                "production_plan" in effective_models
                and not updated_plan.ready_for_human_review
                and (project_dir / PRODUCTION_PLAN_JSON_REL).is_file()
            ):
                pp = effective_models["production_plan"].model_copy(
                    update={"ready_for_human_review": False}
                )
                _atomic_write_text(
                    project_dir / PRODUCTION_PLAN_JSON_REL,
                    pp.model_dump_json(indent=2) + "\n",
                )
                pp_sha = compute_sha256(project_dir / PRODUCTION_PLAN_JSON_REL)
                artifacts_meta["production_plan"] = artifacts_meta["production_plan"].model_copy(
                    update={"sha256": pp_sha}
                )
                _atomic_write_text(
                    project_dir / GENERATION_META_REL,
                    updated_meta.model_copy(update={"artifacts": artifacts_meta}).model_dump_json(indent=2) + "\n",
                )
                _, updated_plan = self.analyze(project_dir=project_dir, project_id=project_id)

            # Advance lifecycle strictly to STORYBOARD when all creative artifacts are coherent
            if updated_plan.ready_for_human_review and self.lifecycle_manager is not None:
                curr = self.lifecycle_manager.registry.get_project(project_id).lifecycle_status
                steps = [
                    (LifecycleStage.DRAFT, LifecycleStage.RESEARCH, "Creative brief validated."),
                    (LifecycleStage.RESEARCH, LifecycleStage.SCRIPT, "Research evidence verified."),
                    (
                        LifecycleStage.SCRIPT,
                        LifecycleStage.STORYBOARD,
                        "Creative package regenerated and ready for human review.",
                    ),
                ]
                for req_from, tgt, note in steps:
                    if curr == req_from:
                        manifest = self.lifecycle_manager.transition(
                            project_id=project_id,
                            target_stage=tgt,
                            notes=note,
                        )
                        curr = manifest.lifecycle_status

            outcome_status = (
                "regenerated" if updated_plan.ready_for_human_review else "partially_regenerated"
            )
            return RegenerationOutcome(
                project_id=project_id,
                status=outcome_status,
                dry_run=False,
                committed_artifacts=committed_order,
                preserved_fresh_artifacts=preserved_fresh,
                plan=updated_plan,
            )
        except Exception as exc:
            # Deterministic rollback to pre-transaction snapshot
            for path, original_bytes in snapshots.items():
                if original_bytes is None:
                    if path.exists():
                        path.unlink()
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(original_bytes)
            if history_dir.is_dir():
                for hist_file in history_dir.iterdir():
                    if hist_file not in existing_history and hist_file.is_file():
                        hist_file.unlink()
            if self.lifecycle_manager is not None:
                try:
                    self.lifecycle_manager.registry.sync_project_from_disk(project_dir)
                except Exception:
                    pass
            if isinstance(exc, RegenerationError):
                raise
            raise RegenerationError(f"Atomic regeneration rollback triggered: {exc}") from exc
