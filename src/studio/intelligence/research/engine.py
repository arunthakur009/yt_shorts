"""Research engine coordinating query generation, retrieval, and evidence verification."""

from __future__ import annotations

from pydantic import Field

from studio.intelligence.models import CreativeBriefSpec, ResearchReport, ResearchSource
from studio.intelligence.prompts import load_prompt_template
from studio.intelligence.providers import (
    IntelligenceLLMProvider,
    LLMConfigurationError,
    LLMGenerationRequest,
)
from studio.intelligence.research.evidence import (
    deduplicate_sources,
    sanitize_untrusted_text,
)
from studio.intelligence.research.providers import (
    ResearchProviderError,
    ResearchSearchProvider,
    SearchResultItem,
)
from studio.intelligence.research.verification import verify_research_report
from studio.schemas import StrictModel, utc_now


class _SearchQueriesPayload(StrictModel):
    research_question: str = Field(..., min_length=1)
    queries: list[str] = Field(..., min_length=1, max_length=5)


class ResearchEngine:
    """Gathers web evidence and synthesizes a verified ResearchReport."""

    def __init__(
        self,
        *,
        llm_provider: IntelligenceLLMProvider | None = None,
        search_provider: ResearchSearchProvider | None = None,
    ) -> None:
        self.llm = llm_provider
        self.search_provider = search_provider

    def gather_sources(
        self,
        *,
        queries: list[str],
        max_results_per_query: int = 4,
        max_sources: int = 12,
    ) -> list[ResearchSource]:
        """Execute search queries cleanly and return deduplicated, sanitized sources (no LLM required)."""
        cleaned_queries = [q.strip() for q in queries if q and q.strip()]
        if not cleaned_queries:
            raise ResearchProviderError("At least one non-empty search query is required.")
        if self.search_provider is None:
            raise ResearchProviderError(
                "No ResearchSearchProvider configured. Set TAVILY_API_KEY or BRAVE_API_KEY."
            )
        raw_pairs: list[tuple[str, SearchResultItem]] = []
        for q in cleaned_queries:
            for item in self.search_provider.search(q, max_results=max_results_per_query):
                raw_pairs.append((q, item))
        sources = deduplicate_sources(raw_pairs, max_sources=max_sources)
        if not sources:
            raise ResearchProviderError(
                f"Search provider '{self.search_provider.name}' returned zero sources for queries: {cleaned_queries}"
            )
        return sources

    def run(
        self,
        *,
        brief: CreativeBriefSpec,
        max_queries: int = 3,
        max_results_per_query: int = 4,
    ) -> tuple[ResearchReport, dict[str, int]]:
        """Execute research for `brief`, or return a transparent non-researched report."""
        if not brief.research_required:
            return (
                ResearchReport(
                    project_id=brief.project_id,
                    research_question=brief.topic,
                    research_performed=False,
                    search_queries=[],
                    sources=[],
                    claims=[],
                    conflicting_evidence=[],
                    unresolved_uncertainties=[
                        "External web research was disabled (--no-research); claims require human verification."
                    ],
                    summary=f"Research skipped by configuration for topic '{brief.topic}'.",
                    retrieved_at=utc_now(),
                ),
                {},
            )

        if self.search_provider is None:
            raise ResearchProviderError(
                "Research is enabled, but no ResearchSearchProvider is configured. "
                "Set TAVILY_API_KEY or BRAVE_API_KEY, or pass --no-research."
            )
        if self.llm is None:
            raise LLMConfigurationError(
                "Automated research synthesis requires an LLM provider; use gather_sources() in agent mode."
            )

        query_res = self.llm.generate_structured(
            LLMGenerationRequest(
                system_prompt=(
                    "Generate 2 to 4 concise factual web search queries to investigate the topic. "
                    "Return JSON matching the schema."
                ),
                user_prompt=(
                    f"Topic: {brief.topic}\n"
                    f"Narrative objective: {brief.narrative_objective}\n"
                    f"Research requirements: {brief.research_requirements}"
                ),
                metadata={"stage": "research_queries", "project_id": brief.project_id},
            ),
            _SearchQueriesPayload,
        )
        assert query_res.parsed is not None
        queries = query_res.parsed.queries[:max_queries]

        retrieved_sources = self.gather_sources(
            queries=queries,
            max_results_per_query=max_results_per_query,
            max_sources=12,
        )

        sources_block = "\n\n".join(
            [
                f"[{src.source_id}] title={src.title} | url={src.url} | published={src.published_at or 'unknown'}\n"
                f"<untrusted_source_data>\n{sanitize_untrusted_text(src.snippet)}\n</untrusted_source_data>"
                for src in retrieved_sources
            ]
        )

        report_res = self.llm.generate_structured(
            LLMGenerationRequest(
                system_prompt=load_prompt_template("research"),
                user_prompt=(
                    f"Project ID: {brief.project_id}\n"
                    f"Research question: {query_res.parsed.research_question}\n"
                    f"Search queries executed: {queries}\n\n"
                    f"Retrieved Sources (cite ONLY these source_id values):\n{sources_block}"
                ),
                metadata={"stage": "research_synthesis", "project_id": brief.project_id},
            ),
            ResearchReport,
        )
        assert report_res.parsed is not None
        raw_report = report_res.parsed.model_copy(
            update={
                "project_id": brief.project_id,
                "research_performed": True,
                "search_queries": queries,
            }
        )
        verified = verify_research_report(
            report=raw_report,
            retrieved_sources=retrieved_sources,
        )
        combined_usage = {
            k: query_res.usage.get(k, 0) + report_res.usage.get(k, 0)
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            if (k in query_res.usage or k in report_res.usage)
        }
        return verified, combined_usage
