"""OpenRouter LLM provider using httpx with strict Pydantic validation & bounded retries."""

from __future__ import annotations

import json
import os
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from studio.intelligence.providers.base import (
    LLMConfig,
    LLMConfigurationError,
    LLMGenerationRequest,
    LLMGenerationResult,
    LLMProviderError,
    LLMResponseValidationError,
    extract_json_payload,
    sanitize_secret_text,
    to_strict_json_schema,
)

T = TypeVar("T", bound=BaseModel)
TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class OpenRouterProvider:
    """OpenRouter REST implementation of `IntelligenceLLMProvider`."""

    def __init__(
        self,
        config: LLMConfig | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        app_name: str = "Beyond the Unknown Studio",
    ) -> None:
        self.config = config or LLMConfig()
        self._transport = transport
        self.app_name = app_name

    @property
    def name(self) -> str:
        return "openrouter"

    @property
    def model(self) -> str:
        return self.config.model

    def _get_api_key(self) -> str:
        key = os.environ.get(self.config.api_key_env, "").strip()
        if not key:
            raise LLMConfigurationError(
                f"Environment variable '{self.config.api_key_env}' is not set. "
                "Export your OpenRouter API key to use live Stage 4 LLM generation."
            )
        return key

    def health_check(self) -> tuple[bool, str]:
        key = os.environ.get(self.config.api_key_env, "").strip()
        if not key:
            return (
                False,
                f"Missing {self.config.api_key_env}. Set it in your environment for OpenRouter ({self.config.model}).",
            )
        return True, f"OpenRouter configured (model={self.config.model}, env={self.config.api_key_env})."

    def _build_client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.config.base_url.rstrip("/"),
            timeout=self.config.timeout_seconds,
            transport=self._transport,
        )

    def _post_chat(
        self,
        *,
        messages: list[dict[str, str]],
        model: str,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        api_key = self._get_api_key()
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-Title": self.app_name,
        }
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format is not None:
            payload["response_format"] = response_format
            payload["provider"] = {"require_parameters": True}

        with self._build_client() as client:
            try:
                resp = client.post("/chat/completions", headers=headers, json=payload)
            except httpx.HTTPError as exc:
                raise LLMProviderError(
                    sanitize_secret_text(f"OpenRouter transport error: {exc}", api_key)
                ) from exc

        if resp.status_code in TRANSIENT_HTTP_CODES:
            raise _TransientLLMError(
                sanitize_secret_text(
                    f"OpenRouter transient HTTP {resp.status_code}: {resp.text[:300]}",
                    api_key,
                )
            )
        if resp.status_code >= 400:
            raise LLMProviderError(
                sanitize_secret_text(
                    f"OpenRouter HTTP {resp.status_code} for model '{model}': {resp.text[:300]}",
                    api_key,
                )
            )
        try:
            return resp.json()
        except json.JSONDecodeError as exc:
            raise LLMResponseValidationError(
                f"OpenRouter returned non-JSON HTTP response: {exc}"
            ) from exc

    @staticmethod
    def _extract_content_and_usage(data: dict[str, Any]) -> tuple[str, dict[str, int]]:
        choices = data.get("choices") or []
        if not choices:
            raise LLMResponseValidationError("OpenRouter response contained no choices.")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LLMResponseValidationError("OpenRouter response message content was empty.")
        raw_usage = data.get("usage") or {}
        usage = {
            str(k): int(v)
            for k, v in raw_usage.items()
            if isinstance(v, (int, float)) and k in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        return content, usage

    def generate_text(self, request: LLMGenerationRequest) -> LLMGenerationResult[Any]:
        model = request.model or self.config.model
        temperature = (
            request.temperature if request.temperature is not None else self.config.temperature
        )
        max_tokens = (
            request.max_tokens if request.max_tokens is not None else self.config.max_tokens
        )
        messages = [
            {"role": "system", "content": request.system_prompt},
            {"role": "user", "content": request.user_prompt},
        ]

        last_error: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            try:
                data = self._post_chat(
                    messages=messages,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                content, usage = self._extract_content_and_usage(data)
                return LLMGenerationResult(
                    text=content,
                    parsed=None,
                    model=str(data.get("model", model)),
                    provider=self.name,
                    usage=usage,
                    request_metadata={**request.metadata, "attempt": attempt + 1},
                )
            except _TransientLLMError as exc:
                last_error = exc
                continue
            except LLMProviderError as exc:
                if "transport error" in str(exc).lower() and attempt < self.config.max_retries:
                    last_error = exc
                    continue
                raise

        raise LLMProviderError(f"OpenRouter text generation failed after retries: {last_error}")

    def generate_structured(
        self,
        request: LLMGenerationRequest,
        schema_cls: type[T],
    ) -> LLMGenerationResult[T]:
        model = request.model or self.config.model
        temperature = (
            request.temperature if request.temperature is not None else self.config.temperature
        )
        max_tokens = (
            request.max_tokens if request.max_tokens is not None else self.config.max_tokens
        )
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_cls.__name__,
                "strict": True,
                "schema": to_strict_json_schema(schema_cls),
            },
        }

        messages: list[dict[str, str]] = [
            {"role": "system", "content": request.system_prompt},
            {"role": "user", "content": request.user_prompt},
        ]

        last_error: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            try:
                data = self._post_chat(
                    messages=messages,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                )
                content, usage = self._extract_content_and_usage(data)
                payload = extract_json_payload(content)
                parsed = schema_cls.model_validate(payload)
                return LLMGenerationResult(
                    text=content,
                    parsed=parsed,
                    model=str(data.get("model", model)),
                    provider=self.name,
                    usage=usage,
                    request_metadata={**request.metadata, "attempt": attempt + 1},
                )
            except _TransientLLMError as exc:
                last_error = exc
                continue
            except (json.JSONDecodeError, ValidationError, LLMResponseValidationError) as exc:
                last_error = exc
                if attempt < self.config.max_retries:
                    messages = [
                        {"role": "system", "content": request.system_prompt},
                        {
                            "role": "user",
                            "content": (
                                f"{request.user_prompt}\n\n"
                                f"Previous output failed schema validation: {exc}. "
                                "Return ONLY valid JSON matching the exact schema."
                            ),
                        },
                    ]
                    continue
                raise LLMResponseValidationError(
                    f"Structured output validation failed for {schema_cls.__name__} "
                    f"after {attempt + 1} attempt(s): {exc}"
                ) from exc
            except LLMProviderError as exc:
                if "transport error" in str(exc).lower() and attempt < self.config.max_retries:
                    last_error = exc
                    continue
                raise

        raise LLMProviderError(
            f"OpenRouter structured generation failed after retries: {last_error}"
        )


class _TransientLLMError(LLMProviderError):
    """Internal marker for retryable HTTP 429/5xx responses."""
