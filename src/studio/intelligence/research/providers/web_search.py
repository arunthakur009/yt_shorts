"""Maintained HTTP web search providers (Tavily and Brave Search) using httpx."""

from __future__ import annotations

import os
from urllib.parse import urlparse

import httpx

from studio.intelligence.providers.base import sanitize_secret_text
from studio.intelligence.research.providers.base import (
    ResearchProviderError,
    ResearchSearchProvider,
    SearchResultItem,
)

SUPPORTED_SEARCH_PROVIDERS: tuple[str, ...] = ("tavily", "brave")


class TavilySearchProvider:
    """Web research provider backed by Tavily Search REST API."""

    def __init__(
        self,
        *,
        api_key_env: str = "TAVILY_API_KEY",
        timeout_seconds: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.api_key_env = api_key_env
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def name(self) -> str:
        return "tavily"

    def health_check(self) -> tuple[bool, str]:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            return False, f"Missing {self.api_key_env} for Tavily search."
        return True, f"Tavily configured (env={self.api_key_env})."

    def search(self, query: str, *, max_results: int = 5) -> list[SearchResultItem]:
        api_key = os.environ.get(self.api_key_env, "").strip()
        if not api_key:
            raise ResearchProviderError(
                f"Environment variable '{self.api_key_env}' is not set for Tavily web search."
            )
        with httpx.Client(timeout=self.timeout_seconds, transport=self._transport) as client:
            try:
                resp = client.post(
                    "https://api.tavily.com/search",
                    json={
                        "api_key": api_key,
                        "query": query,
                        "max_results": max(1, min(10, max_results)),
                        "search_depth": "basic",
                        "include_answer": False,
                    },
                )
            except httpx.HTTPError as exc:
                raise ResearchProviderError(
                    sanitize_secret_text(f"Tavily transport error: {exc}", api_key)
                ) from exc

        if resp.status_code >= 400:
            raise ResearchProviderError(
                sanitize_secret_text(f"Tavily HTTP {resp.status_code}: {resp.text[:240]}", api_key)
            )
        payload = resp.json()
        items: list[SearchResultItem] = []
        for raw in payload.get("results", []):
            url = str(raw.get("url", "")).strip()
            title = str(raw.get("title", "")).strip() or url
            if not url:
                continue
            items.append(
                SearchResultItem(
                    url=url,
                    title=title,
                    snippet=str(raw.get("content", ""))[:2000],
                    published_at=raw.get("published_date"),
                    domain=urlparse(url).netloc.lower(),
                    provider=self.name,
                )
            )
        return items


class BraveSearchProvider:
    """Web research provider backed by Brave Search REST API."""

    def __init__(
        self,
        *,
        api_key_env: str = "BRAVE_API_KEY",
        timeout_seconds: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.api_key_env = api_key_env
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def name(self) -> str:
        return "brave"

    def health_check(self) -> tuple[bool, str]:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            return False, f"Missing {self.api_key_env} for Brave search."
        return True, f"Brave Search configured (env={self.api_key_env})."

    def search(self, query: str, *, max_results: int = 5) -> list[SearchResultItem]:
        api_key = os.environ.get(self.api_key_env, "").strip()
        if not api_key:
            raise ResearchProviderError(
                f"Environment variable '{self.api_key_env}' is not set for Brave web search."
            )
        with httpx.Client(timeout=self.timeout_seconds, transport=self._transport) as client:
            try:
                resp = client.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
                    params={"q": query, "count": max(1, min(10, max_results))},
                )
            except httpx.HTTPError as exc:
                raise ResearchProviderError(
                    sanitize_secret_text(f"Brave transport error: {exc}", api_key)
                ) from exc

        if resp.status_code >= 400:
            raise ResearchProviderError(
                sanitize_secret_text(f"Brave HTTP {resp.status_code}: {resp.text[:240]}", api_key)
            )
        payload = resp.json()
        results = payload.get("web", {}).get("results", [])
        items: list[SearchResultItem] = []
        for raw in results:
            url = str(raw.get("url", "")).strip()
            title = str(raw.get("title", "")).strip() or url
            if not url:
                continue
            items.append(
                SearchResultItem(
                    url=url,
                    title=title,
                    snippet=str(raw.get("description", ""))[:2000],
                    published_at=raw.get("age"),
                    domain=urlparse(url).netloc.lower(),
                    provider=self.name,
                )
            )
        return items


def resolve_search_provider(name: str | None = None) -> ResearchSearchProvider:
    """Resolve a configured web search provider or raise an actionable error."""
    chosen = (name or os.environ.get("STUDIO_SEARCH_PROVIDER", "")).strip().lower()
    if chosen == "tavily":
        return TavilySearchProvider()
    if chosen == "brave":
        return BraveSearchProvider()
    if chosen:
        raise ResearchProviderError(
            f"Unsupported search provider '{chosen}'. Supported: {', '.join(SUPPORTED_SEARCH_PROVIDERS)}."
        )
    if os.environ.get("TAVILY_API_KEY", "").strip():
        return TavilySearchProvider()
    if os.environ.get("BRAVE_API_KEY", "").strip():
        return BraveSearchProvider()
    raise ResearchProviderError(
        "No web search credentials configured. Set TAVILY_API_KEY or BRAVE_API_KEY "
        "(or pass --no-research to skip external web search)."
    )
