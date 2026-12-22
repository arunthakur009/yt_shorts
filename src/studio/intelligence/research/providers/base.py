"""Replaceable web research search provider protocol and data types."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class ResearchProviderError(Exception):
    """Raised when a search provider is unconfigured or fails retrieval."""


@dataclass(frozen=True)
class SearchResultItem:
    """Normalized search result returned by a ResearchSearchProvider."""

    url: str
    title: str
    snippet: str
    published_at: str | None = None
    domain: str = ""
    provider: str = "web_search"


@runtime_checkable
class ResearchSearchProvider(Protocol):
    """Protocol implemented by replaceable web search integrations."""

    @property
    def name(self) -> str:
        """Unique search provider identifier (e.g. 'tavily', 'brave')."""
        ...

    def health_check(self) -> tuple[bool, str]:
        """Verify search credentials and readiness without issuing a query."""
        ...

    def search(self, query: str, *, max_results: int = 5) -> list[SearchResultItem]:
        """Execute a bounded search query and return normalized results."""
        ...
