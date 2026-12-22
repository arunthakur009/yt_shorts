"""Citation & evidence verification enforcing zero fabricated sources."""

from __future__ import annotations

from studio.intelligence.models import (
    ClaimStatus,
    FactualClaim,
    ResearchReport,
    ResearchSource,
)


def verify_research_report(
    *,
    report: ResearchReport,
    retrieved_sources: list[ResearchSource],
) -> ResearchReport:
    """Verify every citation in `report` against `retrieved_sources` and downgrade unsupported claims."""
    retrieved_by_id = {src.source_id: src for src in retrieved_sources}
    retrieved_urls = {src.url for src in retrieved_sources}

    uncertainties = list(report.unresolved_uncertainties)

    # Detect and reject any LLM-invented URLs in `report.sources`
    fabricated_urls = [
        src.url for src in report.sources if src.url not in retrieved_urls
    ]
    if fabricated_urls:
        uncertainties.append(
            f"Removed {len(fabricated_urls)} unretrieved/fabricated source URL(s) from LLM output."
        )

    # Keep summaries from LLM only when source_id matches a real retrieved source
    llm_summaries = {
        src.source_id: src.summary
        for src in report.sources
        if src.source_id in retrieved_by_id and src.summary.strip()
    }
    verified_sources = [
        src.model_copy(update={"summary": llm_summaries.get(src.source_id, src.summary)})
        for src in retrieved_sources
    ]

    verified_claims: list[FactualClaim] = []
    for claim in report.claims:
        valid_ids = [
            sid for sid in claim.supporting_source_ids if sid in retrieved_by_id
        ]
        invalid_ids = [
            sid for sid in claim.supporting_source_ids if sid not in retrieved_by_id
        ]

        status = claim.status
        confidence = claim.confidence
        notes = claim.notes

        if invalid_ids:
            note_add = f"Stripped unknown source_id(s): {', '.join(invalid_ids)}."
            notes = f"{notes} {note_add}".strip()

        if not valid_ids and status in (
            ClaimStatus.VERIFIED,
            ClaimStatus.PARTIALLY_SUPPORTED,
        ):
            status = ClaimStatus.UNVERIFIED
            confidence = min(confidence, 0.35)
            downgrade_note = "Downgraded to unverified: no valid retrieved source citation."
            notes = f"{notes} {downgrade_note}".strip()

        verified_claims.append(
            claim.model_copy(
                update={
                    "supporting_source_ids": valid_ids,
                    "status": status,
                    "confidence": confidence,
                    "notes": notes,
                }
            )
        )

    return report.model_copy(
        update={
            "sources": verified_sources,
            "claims": verified_claims,
            "unresolved_uncertainties": uncertainties,
        }
    )
