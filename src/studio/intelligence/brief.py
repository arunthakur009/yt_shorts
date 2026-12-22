"""Creative brief interpreter converting a single prompt into CreativeBriefSpec."""

from __future__ import annotations

from typing import Literal

from studio.intelligence.models import CreativeBriefSpec
from studio.intelligence.prompts import load_prompt_template
from studio.intelligence.providers import IntelligenceLLMProvider, LLMGenerationRequest
from studio.schemas import VisualStyle


class BriefInterpreter:
    """Interprets a natural-language prompt into a validated CreativeBriefSpec."""

    def __init__(self, llm_provider: IntelligenceLLMProvider) -> None:
        self.llm = llm_provider

    def interpret(
        self,
        *,
        project_id: str,
        prompt: str,
        duration_seconds: int | None = None,
        language: str | None = None,
        style: VisualStyle | None = None,
        renderer_preference: Literal["code_driven", "hyperframes"] | None = None,
        research_enabled: bool | None = None,
    ) -> tuple[CreativeBriefSpec, dict[str, int]]:
        """Invoke the LLM provider and apply explicit user overrides deterministically."""
        system_prompt = load_prompt_template("brief")
        hints: list[str] = [f"Project ID: {project_id}", f"User prompt: {prompt}"]
        if duration_seconds is not None:
            hints.append(f"Requested target_duration_seconds: {duration_seconds}")
        if language is not None:
            hints.append(f"Requested language: {language}")
        if style is not None:
            hints.append(f"Requested visual_style: {style.value}")
        if renderer_preference is not None:
            hints.append(f"Requested renderer_preference: {renderer_preference}")
        if research_enabled is not None:
            hints.append(f"Research enabled: {research_enabled}")

        res = self.llm.generate_structured(
            LLMGenerationRequest(
                system_prompt=system_prompt,
                user_prompt="\n".join(hints),
                metadata={"stage": "brief", "project_id": project_id},
            ),
            CreativeBriefSpec,
        )
        assert res.parsed is not None
        updates: dict[str, object] = {
            "project_id": project_id,
            "original_prompt": prompt,
        }
        if duration_seconds is not None:
            updates["target_duration_seconds"] = duration_seconds
        if language is not None:
            updates["language"] = language
        if style is not None:
            updates["visual_style"] = style
            updates["storytelling_style"] = style.value
        if renderer_preference is not None:
            updates["renderer_preference"] = renderer_preference
        if research_enabled is not None:
            updates["research_required"] = research_enabled

        return res.parsed.model_copy(update=updates), res.usage
