"""Vendor-neutral LLM provider protocol, configuration, and JSON schema utilities."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field

from studio.schemas import StrictModel

T = TypeVar("T", bound=BaseModel)

DEFAULT_OPENROUTER_MODEL = "openai/gpt-4o-mini"


class LLMProviderError(Exception):
    """Base exception for LLM provider failures."""


class LLMConfigurationError(LLMProviderError):
    """Raised when required provider credentials or settings are missing."""


class LLMResponseValidationError(LLMProviderError):
    """Raised when an LLM output fails JSON parsing or Pydantic validation."""


class LLMConfig(StrictModel):
    """Runtime settings for an Intelligence LLM provider."""

    provider: str = Field(default="openrouter", min_length=1)
    model: str = Field(default=DEFAULT_OPENROUTER_MODEL, min_length=1)
    api_key_env: str = Field(default="OPENROUTER_API_KEY", min_length=1)
    base_url: str = Field(default="https://openrouter.ai/api/v1", min_length=1)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2500, ge=128, le=16384)
    timeout_seconds: float = Field(default=45.0, gt=1.0, le=300.0)
    max_retries: int = Field(default=2, ge=0, le=5)


@dataclass(frozen=True)
class LLMGenerationRequest:
    """Prompt payload sent to an IntelligenceLLMProvider."""

    system_prompt: str
    user_prompt: str
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMGenerationResult(Generic[T]):
    """Response wrapper containing raw text, validated model, usage, and metadata."""

    text: str
    parsed: T | None
    model: str
    provider: str
    usage: dict[str, int] = field(default_factory=dict)
    request_metadata: dict[str, Any] = field(default_factory=dict)


def sanitize_secret_text(text: str, secret: str | None) -> str:
    """Scrub any API key or Bearer credential from error messages before logging/raising."""
    cleaned = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer <REDACTED>", text)
    if secret and len(secret) >= 6:
        cleaned = cleaned.replace(secret, "<REDACTED>")
    return cleaned


def extract_json_payload(raw_text: str) -> Any:
    """Extract and parse a JSON object or array from raw LLM text."""
    stripped = raw_text.strip()
    fence_match = re.match(r"^```(?:json)?\s*\n(.*?)\n```$", stripped, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        stripped = fence_match.group(1).strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        first_obj = stripped.find("{")
        last_obj = stripped.rfind("}")
        if first_obj != -1 and last_obj > first_obj:
            return json.loads(stripped[first_obj : last_obj + 1])
        raise


def to_strict_json_schema(schema_cls: type[BaseModel]) -> dict[str, Any]:
    """Generate a JSON Schema dict compatible with OpenRouter strict structured outputs."""
    raw = schema_cls.model_json_schema()

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            updated = {k: _walk(v) for k, v in node.items()}
            if updated.get("type") == "object" and "additionalProperties" not in updated:
                updated["additionalProperties"] = False
            return updated
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    return _walk(raw)


@runtime_checkable
class IntelligenceLLMProvider(Protocol):
    """Protocol implemented by all Stage 4+ LLM providers."""

    @property
    def name(self) -> str:
        """Unique provider identifier (e.g. 'openrouter')."""
        ...

    @property
    def model(self) -> str:
        """Configured model identifier."""
        ...

    def health_check(self) -> tuple[bool, str]:
        """Verify provider configuration and credentials without making a billable call."""
        ...

    def generate_text(self, request: LLMGenerationRequest) -> LLMGenerationResult[Any]:
        """Generate plain text completion."""
        ...

    def generate_structured(
        self,
        request: LLMGenerationRequest,
        schema_cls: type[T],
    ) -> LLMGenerationResult[T]:
        """Generate JSON output strictly validated against `schema_cls`."""
        ...
