"""Source canonicalization, deduplication, and untrusted-content sanitization."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from studio.intelligence.models import ResearchSource
from studio.intelligence.research.providers import SearchResultItem
from studio.schemas import utc_now

TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"}
)


def canonicalize_url(url: str) -> str:
    """Normalize URL scheme, host casing, tracking params, and trailing fragments."""
    parsed = urlparse(url.strip())
    clean_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_QUERY_PARAMS
    ]
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            urlencode(clean_query),
            "",
        )
    )


def sanitize_untrusted_text(text: str, *, max_len: int = 1500) -> str:
    """Strip control characters and neutralize fence tags in retrieved web text."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    cleaned = re.sub(r"</?untrusted_source_data[^>]*>", "", cleaned, flags=re.IGNORECASE)
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len]


def deduplicate_sources(
    items_with_queries: list[tuple[str, SearchResultItem]],
    *,
    max_sources: int = 12,
) -> list[ResearchSource]:
    """Deduplicate retrieved search results by canonical URL and assign source IDs."""
    seen_urls: set[str] = set()
    sources: list[ResearchSource] = []
    now = utc_now()

    for query, item in items_with_queries:
        canon = canonicalize_url(item.url)
        if not canon or canon in seen_urls:
            continue
        seen_urls.add(canon)
        idx = len(sources) + 1
        sources.append(
            ResearchSource(
                source_id=f"src_{idx:02d}",
                url=item.url.strip(),
                title=sanitize_untrusted_text(item.title, max_len=300) or item.url.strip(),
                domain=item.domain or urlparse(canon).netloc.lower(),
                published_at=item.published_at,
                retrieved_at=now,
                snippet=sanitize_untrusted_text(item.snippet, max_len=1500),
                summary="",
                query=query,
                provider=item.provider,
            )
        )
        if len(sources) >= max_sources:
            break

    return sources
