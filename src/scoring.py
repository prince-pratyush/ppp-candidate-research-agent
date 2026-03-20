"""Weighted criteria scoring system.

Key Innovation #3: Transparent, auditable scoring with explicit weights.
Consultant sees exactly why a candidate scored 7.8/10.
"""

import re
import logging

from .schemas import (
    CriterionScore,
    EnrichedCandidate,
    RoleFitBreakdown,
)

logger = logging.getLogger(__name__)


# Role criteria with weights (total = 1.0)
ROLE_CRITERIA = {
    "years_experience": {
        "weight": 0.20,
        "description": "Years of experience in funds management distribution",
        "thresholds": {
            "exceeded": 15,  # 15+ years
            "fully_met": 10,  # 10-14 years
            "partial": 5,  # 5-9 years
        },
    },
    "institutional_track_record": {
        "weight": 0.20,
        "description": "Track record with institutional investors",
        "keywords": [
            "institutional",
            "super fund",
            "superannuation",
            "platform",
            "pension",
            "sovereign wealth",
        ],
    },
    "network_reach": {
        "weight": 0.15,
        "description": "Network across target investor segments",
        "keywords": [
            "relationship",
            "network",
            "family office",
            "dealer group",
            "ifa",
            "financial adviser",
            "wholesale",
        ],
    },
    "team_leadership": {
        "weight": 0.15,
        "description": "Team management experience",
        "keywords": [
            "team",
            "led",
            "managed",
            "direct reports",
            "leadership",
            "built",
            "grew",
        ],
    },
    "product_knowledge": {
        "weight": 0.15,
        "description": "Product expertise across asset classes",
        "keywords": [
            "equities",
            "fixed income",
            "alternatives",
            "multi-asset",
            "active",
            "passive",
            "etf",
        ],
    },
    "market_profile": {
        "weight": 0.15,
        "description": "Public profile in Australian market",
        "keywords": [
            "speaker",
            "quoted",
            "media",
            "conference",
            "panel",
            "interview",
            "thought leader",
        ],
    },
}


def _extract_years_experience(text: str) -> int | None:
    """Extract years of experience from text."""
    # Look for explicit year mentions
    patterns = [
        r"(\d+)\+?\s*years?\s*(?:of\s+)?(?:experience|in)",
        r"(?:over|more than)\s+(\d+)\s*years?",
        r"(\d+)\s*years?\s*(?:track record|career)",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            years = int(match.group(1))
            if 1 <= years <= 50:  # Sanity check
                return years

    return None


def _count_keyword_matches(text: str, keywords: list[str]) -> list[str]:
    """Find matching keywords in text."""
    text_lower = text.lower()
    matches = []
    for keyword in keywords:
        if keyword.lower() in text_lower:
            matches.append(keyword)
    return matches


def _score_criterion(
    criterion_name: str,
    config: dict,
    enriched: EnrichedCandidate,
) -> CriterionScore:
    """Score a single criterion."""
    weight = config["weight"]
    max_points = weight * 10  # Scale to 10-point system

    # Combine all text for keyword matching — include raw search results
    text_parts = [
        enriched.career_facts,
        enriched.current_role_details,
        enriched.employer_context,
        enriched.timing_signals,
        enriched.current_title,
        enriched.current_employer,
    ]
    if enriched.raw_search_results:
        for r in enriched.raw_search_results.career_results:
            text_parts.append(r.snippet)
        for r in enriched.raw_search_results.company_results:
            text_parts.append(r.snippet)
        for r in enriched.raw_search_results.candidate_news_results:
            text_parts.append(r.snippet)
        for r in enriched.raw_search_results.employer_news_results:
            text_parts.append(r.snippet)
    full_text = " ".join(text_parts)

    if criterion_name == "years_experience":
        years = _extract_years_experience(full_text)
        thresholds = config["thresholds"]

        if years is None:
            # Estimate based on seniority
            if any(
                title in enriched.current_title.lower()
                for title in ["head", "director", "chief"]
            ):
                result = "PARTIAL"
                points = max_points * 0.6
                evidence = "Senior title suggests 8+ years (exact tenure unconfirmed)"
            else:
                result = "PARTIAL"
                points = max_points * 0.4
                evidence = "Experience level not explicitly stated"
        elif years >= thresholds["exceeded"]:
            result = "EXCEEDED"
            points = max_points * 1.2  # Bonus for exceeding
            evidence = f"{years} years confirmed (exceeds 15-year target)"
        elif years >= thresholds["fully_met"]:
            result = "FULLY_MET"
            points = max_points
            evidence = f"{years} years confirmed (meets 10+ year requirement)"
        elif years >= thresholds["partial"]:
            result = "PARTIAL"
            points = max_points * 0.6
            evidence = f"{years} years confirmed (below 10-year target)"
        else:
            result = "NOT_MET"
            points = max_points * 0.2
            evidence = f"Only {years} years experience found"

    else:
        # Keyword-based criteria
        keywords = config.get("keywords", [])
        matches = _count_keyword_matches(full_text, keywords)

        if len(matches) >= 3:
            result = "EXCEEDED"
            points = max_points * 1.2
            evidence = f"Strong evidence: {', '.join(matches[:4])}"
        elif len(matches) >= 2:
            result = "FULLY_MET"
            points = max_points
            evidence = f"Evidence: {', '.join(matches)}"
        elif len(matches) == 1:
            result = "PARTIAL"
            points = max_points * 0.5
            evidence = f"Limited evidence: {matches[0]}"
        else:
            result = "NOT_MET"
            points = 0
            evidence = "No supporting evidence found"

    return CriterionScore(
        criterion=criterion_name,
        weight=weight,
        result=result,
        points=round(points, 2),
        max_points=round(max_points, 2),
        evidence=evidence,
    )


def calculate_role_fit_score(enriched: EnrichedCandidate) -> RoleFitBreakdown:
    """Calculate weighted role fit score with full breakdown.

    Returns transparent scoring - consultant sees exactly why.
    """
    criteria_scores = []
    total_points = 0
    max_total = 0

    for criterion_name, config in ROLE_CRITERIA.items():
        score = _score_criterion(criterion_name, config, enriched)
        criteria_scores.append(score)
        total_points += score.points
        max_total += score.max_points

    # Calculate final score (1-10 scale)
    raw_score = (total_points / max_total) * 10 if max_total > 0 else 5
    # Cap at 10
    final_score = min(10, round(raw_score, 1))

    # Apply verification adjustment (mild — search data still provides signal)
    if enriched.verification.status == "LIMITED":
        has_search_data = bool(
            enriched.raw_search_results
            and (enriched.raw_search_results.career_results
                 or enriched.raw_search_results.company_results)
        )
        penalty = 0.5 if has_search_data else 1.0
        final_score = max(1, final_score - penalty)
        logger.info(f"Applied -{penalty} penalty for LIMITED verification")

    # Generate summary
    exceeded = [s for s in criteria_scores if s.result == "EXCEEDED"]
    not_met = [s for s in criteria_scores if s.result == "NOT_MET"]

    summary_parts = []
    if exceeded:
        summary_parts.append(f"Strong in: {', '.join(s.criterion for s in exceeded)}")
    if not_met:
        summary_parts.append(f"Gaps: {', '.join(s.criterion for s in not_met)}")
    if not summary_parts:
        summary_parts.append("Meets core requirements across all criteria")

    summary = ". ".join(summary_parts)

    logger.info(f"Role fit score for {enriched.full_name}: {final_score}/10")

    return RoleFitBreakdown(
        total_score=final_score,
        criteria_scores=criteria_scores,
        summary=summary,
    )


def format_scoring_for_prompt(breakdown: RoleFitBreakdown) -> str:
    """Format scoring breakdown for injection into Claude prompt."""
    lines = [f"ROLE FIT SCORE: {breakdown.total_score}/10", "", "Breakdown:"]

    for score in breakdown.criteria_scores:
        lines.append(
            f"  - {score.criterion}: {score.result} ({score.points}/{score.max_points}) - {score.evidence}"
        )

    lines.append("")
    lines.append(f"Summary: {breakdown.summary}")

    return "\n".join(lines)
