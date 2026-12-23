"""Storyboard intelligence engine converting ScriptPlan to CreativeStoryboardPlan."""

from __future__ import annotations

from studio.intelligence.models import (
    CreativeBriefSpec,
    CreativeStoryboardPlan,
    ScriptPlan,
)
from studio.intelligence.prompts import load_prompt_template
from studio.intelligence.providers import IntelligenceLLMProvider, LLMGenerationRequest
from studio.intelligence.storyboarding.scene_planner import normalize_and_validate_storyboard
from studio.schemas import VideoConfig


class StoryboardEngine:
    """Generates and validates renderer-compatible storyboards from a ScriptPlan."""

    def __init__(self, llm_provider: IntelligenceLLMProvider) -> None:
        self.llm = llm_provider

    def build(
        self,
        *,
        brief: CreativeBriefSpec,
        script: ScriptPlan,
        video_config: VideoConfig | None = None,
    ) -> tuple[CreativeStoryboardPlan, dict[str, int]]:
        """Translate `brief` and `script` into a validated CreativeStoryboardPlan."""
        v_cfg = video_config or VideoConfig(
            width=brief.width,
            height=brief.height,
            fps=brief.fps,
            target_duration=brief.target_duration_seconds,
            minimum_duration=min(30, brief.target_duration_seconds),
            maximum_duration=max(60, brief.target_duration_seconds),
        )

        segments_text = "\n".join(
            [
                f"- segment={seg.id} | scene_id={seg.scene_id or 'unassigned'} | "
                f"est={seg.estimated_duration_seconds:.2f}s | role={seg.role} | text={seg.text}"
                for seg in script.segments
            ]
        )

        res = self.llm.generate_structured(
            LLMGenerationRequest(
                system_prompt=load_prompt_template("storyboarding"),
                user_prompt=(
                    f"Project ID: {brief.project_id}\n"
                    f"Title: {brief.project_title}\n"
                    f"Target duration: {brief.target_duration_seconds}s @ {brief.fps} FPS\n"
                    f"Preferred renderer: {brief.renderer_preference}\n"
                    f"Visual direction: {brief.visual_direction}\n"
                    f"Script segments:\n{segments_text}\n"
                ),
                metadata={"stage": "storyboarding", "project_id": brief.project_id},
            ),
            CreativeStoryboardPlan,
        )
        assert res.parsed is not None
        raw_plan = res.parsed.model_copy(
            update={
                "project_id": brief.project_id,
                "fps": brief.fps,
                "total_duration": float(brief.target_duration_seconds),
                "visual_backend": brief.visual_backend,
                "renderer_preference": brief.renderer_preference,
            }
        )
        validated = normalize_and_validate_storyboard(
            plan=raw_plan,
            script=script,
            video_config=v_cfg,
        )
        return validated, res.usage
