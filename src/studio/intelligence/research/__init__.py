"""Stage 4 web research, deduplication, and citation verification subsystem."""

from studio.intelligence.research.engine import ResearchEngine
from studio.intelligence.research.evidence import (
    canonicalize_url,
    deduplicate_sources,
    sanitize_untrusted_text,
)
from studio.intelligence.research.providers import (
    BraveSearchProvider,
    ResearchProviderError,
    ResearchSearchProvider,
    SearchResultItem,
    TavilySearchProvider,
    resolve_search_provider,
)
from studio.intelligence.research.verification import verify_research_report

__all__ = [
    "BraveSearchProvider",
    "ResearchEngine",
    "ResearchProviderError",
    "ResearchSearchProvider",
    "SearchResultItem",
    "TavilySearchProvider",
    "canonicalize_url",
    "deduplicate_sources",
    "resolve_search_provider",
    "sanitize_untrusted_text",
    "verify_research_report",
]
