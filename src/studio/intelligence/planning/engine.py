"""Production planner compiling creative artifacts into an executable ProductionPlan."""

from __future__ import annotations

from pathlib import Path

from studio.audio.models import TTSProviderType
from studio.intelligence.models import (
    CreativeBriefSpec,
    CreativeStoryboardPlan,
    PlannedMusicRequirement,
    PlannedSFXRequirement,
    ProductionPlan,
    ProductionRisk,
    ResearchReport,
    ScriptPlan,
)
from studio.intelligence.planning.renderer_mapping import analyze_scene_requirements


class ProductionPlanner:
    """Builds a validated ProductionPlan ready for audio generation and rendering."""

    def build(
        self,
        *,
        project_dir: Path,
        brief: CreativeBriefSpec,
        research: ResearchReport,
        script: ScriptPlan,
        storyboard: CreativeStoryboardPlan,
    ) -> ProductionPlan:
        """Assemble ProductionPlan from creative artifacts without generating media."""
        (
            required_assets,
            reusable_ids,
            imagery_scenes,
            procedural_scenes,
            scene_map,
            risks,
        ) = analyze_scene_requirements(project_dir=project_dir, storyboard=storyboard)

        if not research.research_performed:
            risks.append(
                ProductionRisk(
                    code="unresearched_claims",
                    severity="medium",
                    description="External web research was skipped; factual claims are unverified.",
                    mitigation="Review script claims manually or re-run research before production.",
                )
            )
        if research.conflicting_evidence:
            risks.append(
                ProductionRisk(
                    code="conflicting_research_evidence",
                    severity="low",
                    description=f"{len(research.conflicting_evidence)} conflicting evidence note(s) flagged.",
                    mitigation="Confirm script phrasing presents uncertainty fairly.",
                )
            )
        if storyboard.limitations:
            for item in storyboard.limitations:
                risks.append(
                    ProductionRisk(
                        code="storyboard_limitation",
                        severity="low",
                        description=item,
                    )
                )

        transitions = [
            f"{s.scene_id}: in={s.transition_in.type.value}({s.transition_in.duration}s), "
            f"out={s.transition_out.type.value}({s.transition_out.duration}s)"
            for s in storyboard.scenes
        ]

        sfx_reqs = [
            PlannedSFXRequirement(
                sfx_id=f"sfx_{s.scene_id}",
                scene_id=s.scene_id,
                offset_seconds=0.0,
                description=f"Subtle transition or atmospheric cue for '{s.title}'",
            )
            for s in storyboard.scenes
        ]

        subtitle_mode = (
            "word_highlight" if script.provider == TTSProviderType.EDGE_TTS else "phrase"
        )

        return ProductionPlan(
            project_id=brief.project_id,
            render_backend=storyboard.renderer_preference,
            width=brief.width,
            height=brief.height,
            fps=storyboard.fps,
            aspect_ratio=brief.aspect_ratio,
            target_duration_seconds=storyboard.total_duration,
            subtitle_mode=subtitle_mode,
            required_visual_assets=required_assets,
            reusable_asset_ids=reusable_ids,
            scenes_requiring_imagery=imagery_scenes,
            scenes_using_procedural=procedural_scenes,
            scene_renderer_map=scene_map,
            narration_segment_ids=[seg.id for seg in script.segments],
            music_requirement=PlannedMusicRequirement(
                required=True,
                mood=brief.tone,
                volume=0.25,
                ducking_enabled=True,
                notes=f"Background atmospheric score matching '{brief.storytelling_style}' tone.",
            ),
            sfx_requirements=sfx_reqs,
            transitions=transitions,
            risks=risks,
            reference_ids=list(dict.fromkeys([*brief.reference_ids, *storyboard.reference_ids])),
            ready_for_human_review=True,
        )
