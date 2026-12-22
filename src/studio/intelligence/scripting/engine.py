"""Scriptwriting engine generating duration-checked narration scripts."""

from __future__ import annotations

from studio.audio.models import TTSProviderType
from studio.intelligence.models import (
    CreativeBriefSpec,
    ResearchReport,
    ScriptPlan,
)
from studio.intelligence.prompts import load_prompt_template
from studio.intelligence.providers import (
    IntelligenceLLMProvider,
    LLMConfigurationError,
    LLMGenerationRequest,
)
from studio.intelligence.scripting.structures import (
    calculate_word_budget,
    estimate_segment_duration_seconds,
)


class ScriptDurationExceededError(Exception):
    """Raised when generated script exceeds target duration after bounded revisions."""


class ScriptwritingEngine:
    """Produces a timing-verified ScriptPlan grounded in brief and research."""

    def __init__(self, llm_provider: IntelligenceLLMProvider | None = None) -> None:
        self.llm = llm_provider

    @staticmethod
    def recompute_timings(
        *,
        plan: ScriptPlan,
        target_duration_seconds: float,
        voice: str,
        language: str,
        speed: float,
    ) -> ScriptPlan:
        """Deterministically recalculate word budget and estimated segment durations."""
        return ScriptwritingEngine._recompute_timings(
            plan=plan,
            target_duration_seconds=target_duration_seconds,
            voice=voice,
            language=language,
            speed=speed,
        )

    @staticmethod
    def validate_plan_timing(
        *,
        plan: ScriptPlan,
        target_duration_seconds: float,
        tolerance_seconds: float = 0.8,
    ) -> ScriptPlan:
        """Recompute voice timings and enforce duration bounds without silent truncation."""
        checked = ScriptwritingEngine.recompute_timings(
            plan=plan,
            target_duration_seconds=target_duration_seconds,
            voice=plan.voice,
            language=plan.language,
            speed=plan.speed,
        )
        if checked.estimated_total_duration_seconds > float(target_duration_seconds) + tolerance_seconds:
            raise ScriptDurationExceededError(
                f"Script estimated {checked.estimated_total_duration_seconds:.2f}s, exceeding "
                f"target duration {target_duration_seconds:.1f}s + {tolerance_seconds:.1f}s tolerance."
            )
        checked.to_narration_script()
        return checked

    @staticmethod
    def _recompute_timings(
        *,
        plan: ScriptPlan,
        target_duration_seconds: float,
        voice: str,
        language: str,
        speed: float,
    ) -> ScriptPlan:
        updated_segments = []
        total_est = 0.0
        for seg in plan.segments:
            est = estimate_segment_duration_seconds(
                seg.text,
                voice=voice,
                language=language,
                speed=speed,
                pause_before_ms=seg.pause_before_ms,
                pause_after_ms=seg.pause_after_ms,
            )
            updated_segments.append(seg.model_copy(update={"estimated_duration_seconds": est}))
            total_est += est

        recalculated_budget = calculate_word_budget(
            target_duration_seconds=target_duration_seconds,
            voice=voice,
            language=language,
            speed=speed,
            segment_count=len(updated_segments),
        )
        return plan.model_copy(
            update={
                "target_duration_seconds": float(target_duration_seconds),
                "estimated_total_duration_seconds": round(total_est, 3),
                "word_budget": recalculated_budget,
                "segments": updated_segments,
            }
        )

    def write(
        self,
        *,
        brief: CreativeBriefSpec,
        research: ResearchReport,
        provider: TTSProviderType = TTSProviderType.EDGE_TTS,
        voice: str = "en-US-AndrewNeural",
        speed: float = 1.05,
        max_duration_revisions: int = 2,
    ) -> tuple[ScriptPlan, dict[str, int]]:
        """Generate a ScriptPlan calibrated to the voice's timing budget."""
        if self.llm is None:
            raise LLMConfigurationError(
                "ScriptwritingEngine.write() requires an LLM provider; use validate_plan_timing() in agent mode."
            )
        target_dur = float(brief.target_duration_seconds)
        budget = calculate_word_budget(
            target_duration_seconds=target_dur,
            voice=voice,
            language=brief.language,
            speed=speed,
        )

        claims_summary = "\n".join(
            [
                f"- [{c.claim_id} | {c.status.value}] {c.statement} (sources={c.supporting_source_ids})"
                for c in research.claims
            ]
        ) or "- No external claims verified; frame cautiously without inventing facts."

        base_user_prompt = (
            f"Project ID: {brief.project_id}\n"
            f"Title: {brief.project_title}\n"
            f"Topic: {brief.topic}\n"
            f"Tone / Style: {brief.tone} / {brief.storytelling_style}\n"
            f"Language: {brief.language}\n"
            f"TTS Provider / Voice / Speed: {provider.value} / {voice} / {speed}\n"
            f"Target duration: {target_dur:.1f}s\n"
            f"Word budget: recommended={budget.recommended_words} words, max={budget.max_words} words "
            f"(effective_wps={budget.effective_words_per_second})\n\n"
            f"Research Summary: {research.summary}\n"
            f"Verified & Flagged Claims:\n{claims_summary}\n"
            f"Uncertainties: {research.unresolved_uncertainties}\n"
        )

        total_usage: dict[str, int] = {}
        user_prompt = base_user_prompt

        for attempt in range(max_duration_revisions + 1):
            res = self.llm.generate_structured(
                LLMGenerationRequest(
                    system_prompt=load_prompt_template("scripting"),
                    user_prompt=user_prompt,
                    metadata={"stage": "scripting", "attempt": attempt + 1},
                ),
                ScriptPlan,
            )
            for k, v in res.usage.items():
                total_usage[k] = total_usage.get(k, 0) + v
            assert res.parsed is not None

            normalized = res.parsed.model_copy(
                update={
                    "project_id": brief.project_id,
                    "language": brief.language,
                    "provider": provider,
                    "voice": voice,
                    "speed": speed,
                }
            )
            checked = self._recompute_timings(
                plan=normalized,
                target_duration_seconds=target_dur,
                voice=voice,
                language=brief.language,
                speed=speed,
            )
            if checked.estimated_total_duration_seconds <= target_dur + 0.5:
                checked.to_narration_script()
                return checked, total_usage

            user_prompt = (
                f"{base_user_prompt}\n\n"
                f"REVISION REQUIRED: Previous draft estimated {checked.estimated_total_duration_seconds:.2f}s, "
                f"which exceeds target {target_dur:.1f}s. Tighten the narration text and pauses "
                f"to stay under {budget.recommended_words} words."
            )

        raise ScriptDurationExceededError(
            f"Generated script estimated {checked.estimated_total_duration_seconds:.2f}s, "
            f"exceeding target duration {target_dur:.1f}s after {max_duration_revisions} revision(s)."
        )
