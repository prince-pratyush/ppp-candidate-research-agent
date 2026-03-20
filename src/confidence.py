"""Per-field confidence scoring.

Calculates confidence based on verification results and source quality.
"""

import logging

from .schemas import (
    CandidateBriefing,
    CandidateConfidence,
    EnrichedCandidate,
    FieldConfidence,
    RoleFitBreakdown,
)

logger = logging.getLogger(__name__)


def calculate_field_confidence(
    enriched: EnrichedCandidate,
    briefing: CandidateBriefing,
    scoring: RoleFitBreakdown,
) -> CandidateConfidence:
    """Calculate confidence scores for all briefing fields.

    Based on:
    - Verification status
    - Number of sources
    - Keyword matching
    """
    verification = enriched.verification

    # Career narrative confidence
    if verification.status == "VERIFIED" and len(enriched.sources) >= 2:
        career_conf = FieldConfidence(
            score=0.9,
            basis="verified",
            sources=enriched.sources[:3],
        )
    elif verification.status == "PARTIAL" or len(enriched.sources) >= 1:
        career_conf = FieldConfidence(
            score=0.6,
            basis="inferred",
            sources=enriched.sources[:2],
        )
    else:
        career_conf = FieldConfidence(
            score=0.3,
            basis="estimated",
            sources=[],
        )

    # Tenure confidence
    tenure_keywords = ["since", "joined", "started", "years", "appointed"]
    tenure_text = enriched.current_role_details.lower()
    has_tenure_evidence = any(kw in tenure_text for kw in tenure_keywords)

    if has_tenure_evidence and verification.status == "VERIFIED":
        tenure_conf = FieldConfidence(
            score=0.85,
            basis="verified",
            sources=enriched.sources[:2],
        )
    elif has_tenure_evidence:
        tenure_conf = FieldConfidence(
            score=0.6,
            basis="inferred",
            sources=enriched.sources[:1],
        )
    else:
        tenure_conf = FieldConfidence(
            score=0.4,
            basis="estimated",
            sources=["typical tenure patterns"],
        )

    # Firm AUM confidence
    aum_keywords = ["$", "billion", "million", "aum", "assets under management"]
    aum_text = enriched.employer_context.lower()
    has_aum_evidence = any(kw in aum_text for kw in aum_keywords)

    if has_aum_evidence and "$" in enriched.employer_context:
        aum_conf = FieldConfidence(
            score=0.9,
            basis="verified",
            sources=enriched.sources[:2],
        )
    elif has_aum_evidence:
        aum_conf = FieldConfidence(
            score=0.65,
            basis="inferred",
            sources=enriched.sources[:1],
        )
    else:
        aum_conf = FieldConfidence(
            score=0.4,
            basis="estimated",
            sources=["firm tier estimation"],
        )

    # Mobility signal confidence
    timing_text = enriched.timing_signals.lower()
    has_timing_evidence = len(timing_text) > 50 and any(
        kw in timing_text
        for kw in ["news", "restructure", "acquisition", "announced", "recent"]
    )

    if has_timing_evidence:
        mobility_conf = FieldConfidence(
            score=0.8,
            basis="verified",
            sources=enriched.sources[:2],
        )
    elif timing_text:
        mobility_conf = FieldConfidence(
            score=0.5,
            basis="inferred",
            sources=["tenure patterns"],
        )
    else:
        mobility_conf = FieldConfidence(
            score=0.4,
            basis="estimated",
            sources=["general market patterns"],
        )

    # Role fit confidence (based on scoring)
    exceeded_count = sum(1 for s in scoring.criteria_scores if s.result == "EXCEEDED")
    met_count = sum(1 for s in scoring.criteria_scores if s.result == "FULLY_MET")
    evidence_count = exceeded_count + met_count

    if evidence_count >= 4:
        fit_conf = FieldConfidence(
            score=0.85,
            basis="verified",
            sources=[f"{evidence_count} criteria with evidence"],
        )
    elif evidence_count >= 2:
        fit_conf = FieldConfidence(
            score=0.6,
            basis="inferred",
            sources=[f"{evidence_count} criteria with evidence"],
        )
    else:
        fit_conf = FieldConfidence(
            score=0.4,
            basis="estimated",
            sources=["limited role evidence"],
        )

    # Calculate overall confidence
    overall = (
        career_conf.score * 0.25
        + tenure_conf.score * 0.15
        + aum_conf.score * 0.15
        + mobility_conf.score * 0.20
        + fit_conf.score * 0.25
    )

    # Apply verification penalty
    if verification.status == "LIMITED":
        overall = max(0.2, overall - 0.15)
    elif verification.status == "PARTIAL":
        overall = max(0.3, overall - 0.05)

    confidence = CandidateConfidence(
        overall=round(overall, 2),
        career_narrative=career_conf,
        tenure_years=tenure_conf,
        firm_aum_context=aum_conf,
        mobility_signal=mobility_conf,
        role_fit=fit_conf,
    )

    logger.info(
        f"Confidence for {briefing.full_name}: overall={confidence.overall:.0%}"
    )

    return confidence


def get_confidence_color(score: float) -> str:
    """Get color code for confidence display."""
    if score >= 0.8:
        return "green"
    elif score >= 0.6:
        return "yellow"
    else:
        return "red"


def format_confidence_summary(confidence: CandidateConfidence) -> str:
    """Format confidence for display."""
    lines = [
        f"Overall Confidence: {confidence.overall:.0%}",
        "",
        "Field Breakdown:",
        f"  Career: {confidence.career_narrative.score:.0%} ({confidence.career_narrative.basis})",
        f"  Tenure: {confidence.tenure_years.score:.0%} ({confidence.tenure_years.basis})",
        f"  Firm AUM: {confidence.firm_aum_context.score:.0%} ({confidence.firm_aum_context.basis})",
        f"  Mobility: {confidence.mobility_signal.score:.0%} ({confidence.mobility_signal.basis})",
        f"  Role Fit: {confidence.role_fit.score:.0%} ({confidence.role_fit.basis})",
    ]
    return "\n".join(lines)
