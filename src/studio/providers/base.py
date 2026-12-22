"""Vendor-neutral provider protocols for LLM, image, and narration capabilities."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class LLMRequest:
    """Prompt payload sent to an LLM provider."""

    system_prompt: str
    user_prompt: str
    temperature: float = 0.2
    max_tokens: int = 2048
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMResponse:
    """Structured response returned by an LLM provider."""

    text: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ImageGenerationRequest:
    """Request parameters for generating or sourcing a visual asset."""

    prompt: str
    width: int
    height: int
    output_path: Path
    style_hint: str | None = None
    seed: int | None = None


@dataclass(frozen=True)
class ImageGenerationResult:
    """Result returned by an image provider."""

    output_path: Path
    width: int
    height: int
    provider_name: str


@dataclass(frozen=True)
class NarrationRequest:
    """Request parameters for synthesizing voice narration."""

    text: str
    output_path: Path
    voice_id: str | None = None
    speaking_rate: float = 1.0


@dataclass(frozen=True)
class NarrationResult:
    """Result returned by a narration provider."""

    output_path: Path
    duration_seconds: float
    provider_name: str


@runtime_checkable
class LLMProvider(Protocol):
    """Protocol for language model providers used in research/scripting (Stage 2+)."""

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate text from a structured prompt request."""
        ...


@runtime_checkable
class ImageProvider(Protocol):
    """Protocol for image generation or sourcing providers (Stage 2+)."""

    def generate_image(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        """Produce an image asset at the requested output path."""
        ...


@runtime_checkable
class NarrationProvider(Protocol):
    """Protocol for text-to-speech narration providers (Stage 2+)."""

    def synthesize(self, request: NarrationRequest) -> NarrationResult:
        """Synthesize spoken narration audio to the requested output path."""
        ...
