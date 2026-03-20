"""Entity extraction verification system.

Key Innovation #2: Machine-readable proof of person-company relationships.
Extracts actual text phrases as evidence, not Claude's assertions.
"""

import re
import logging
from difflib import SequenceMatcher

from .schemas import (
    CandidateInput,
    EntityRelationship,
    SearchResults,
    VerificationResult,
)

logger = logging.getLogger(__name__)


# Regex patterns for extracting person-company relationships
RELATIONSHIP_PATTERNS = [
    # "John Smith, Head of Sales at Company X"
    r"(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+),?\s+(?P<title>[\w\s]+?)\s+(?:at|of|for|with)\s+(?P<company>[A-Z][\w\s&,]+?)(?:\.|,|$)",
    # "Company X appoints/names John Smith as Head of Sales"
    r"(?P<company>[A-Z][\w\s&]+?)\s+(?:appoints?|names?|hires?|promotes?)\s+(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s+(?:as\s+)?(?P<title>[\w\s]+?)(?:\.|,|$)",
    # "John Smith is the Head of Sales at Company X"
    r"(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s+(?:is|serves as|works as)\s+(?:the\s+)?(?P<title>[\w\s]+?)\s+(?:at|of|for)\s+(?P<company>[A-Z][\w\s&]+?)(?:\.|,|$)",
    # "Head of Sales John Smith leads Company X's..."
    r"(?P<title>[\w\s]+?)\s+(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s+(?:leads?|heads?|manages?)\s+(?P<company>[A-Z][\w\s&]+?)(?:'s|'s|\.|,|$)",
    # Simple: "John Smith at Company X"
    r"(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\s+(?:at|from)\s+(?P<company>[A-Z][\w\s&]+)",
]


def _name_similarity(name1: str, name2: str) -> float:
    """Calculate similarity between two names."""
    # Normalize names
    n1 = name1.lower().strip()
    n2 = name2.lower().strip()

    # Direct match
    if n1 == n2:
        return 1.0

    # Check if one contains the other
    if n1 in n2 or n2 in n1:
        return 0.9

    # Sequence matching
    return SequenceMatcher(None, n1, n2).ratio()


def _company_similarity(company1: str, company2: str) -> float:
    """Calculate similarity between two company names."""
    # Normalize
    c1 = company1.lower().strip()
    c2 = company2.lower().strip()

    # Remove common suffixes
    for suffix in [" limited", " ltd", " pty", " group", " inc", " corp"]:
        c1 = c1.replace(suffix, "")
        c2 = c2.replace(suffix, "")

    # Direct match after normalization
    if c1 == c2:
        return 1.0

    # Check if one contains the other
    if c1 in c2 or c2 in c1:
        return 0.85

    # Sequence matching
    return SequenceMatcher(None, c1, c2).ratio()


def _title_similarity(title1: str | None, title2: str) -> float:
    """Calculate similarity between titles."""
    if title1 is None:
        return 0.0

    t1 = title1.lower().strip()
    t2 = title2.lower().strip()

    # Direct match
    if t1 == t2:
        return 1.0

    # Key title words
    key_words = ["head", "director", "manager", "senior", "chief", "vp", "distribution", "sales", "bdm"]
    t1_words = set(t1.split())
    t2_words = set(t2.split())

    # Count matching key words
    t1_key = t1_words.intersection(key_words)
    t2_key = t2_words.intersection(key_words)
    common_key = t1_key.intersection(t2_key)

    if common_key:
        return 0.7 + (0.3 * len(common_key) / max(len(t1_key), len(t2_key), 1))

    # Sequence matching
    return SequenceMatcher(None, t1, t2).ratio()


def extract_entity_relationships(
    text: str,
    source_url: str,
    target_name: str,
    target_employer: str,
    target_title: str,
) -> list[EntityRelationship]:
    """Extract person-company relationships from text.

    Returns AUDITABLE PROOF - the exact phrases that show the relationship.
    """
    relationships = []

    for pattern in RELATIONSHIP_PATTERNS:
        for match in re.finditer(pattern, text, re.IGNORECASE | re.MULTILINE):
            groups = match.groupdict()
            matched_name = groups.get("name", "")
            matched_company = groups.get("company", "")
            matched_title = groups.get("title")

            # Calculate similarity scores
            name_sim = _name_similarity(matched_name, target_name)
            company_sim = _company_similarity(matched_company, target_employer)
            title_sim = _title_similarity(matched_title, target_title) if matched_title else 0.5

            # Only include if name and company match well enough
            if name_sim >= 0.7 and company_sim >= 0.6:
                # Get surrounding context (the proof phrase)
                start = max(0, match.start() - 20)
                end = min(len(text), match.end() + 20)
                context = text[start:end].strip()

                # Calculate overall confidence
                confidence = (name_sim * 0.4 + company_sim * 0.3 + title_sim * 0.3)

                relationships.append(
                    EntityRelationship(
                        person_name=matched_name.strip(),
                        title=matched_title.strip() if matched_title else None,
                        company=matched_company.strip(),
                        relationship_phrase=context,
                        source_url=source_url,
                        confidence=round(confidence, 2),
                    )
                )

    return relationships


def verify_candidate(
    candidate: CandidateInput,
    search_results: SearchResults,
) -> VerificationResult:
    """Verify candidate identity across all search results.

    Returns machine-readable verification status with evidence.
    """
    all_relationships: list[EntityRelationship] = []

    # Process all search results
    all_results = (
        search_results.career_results
        + search_results.candidate_news_results
        + search_results.company_results
        + search_results.employer_news_results
    )

    for result in all_results:
        if not result.snippet:
            continue

        relationships = extract_entity_relationships(
            text=result.snippet,
            source_url=result.url,
            target_name=candidate.full_name,
            target_employer=candidate.current_employer,
            target_title=candidate.current_title,
        )
        all_relationships.extend(relationships)

    # Also check titles for matches
    for result in all_results:
        if result.title:
            relationships = extract_entity_relationships(
                text=result.title,
                source_url=result.url,
                target_name=candidate.full_name,
                target_employer=candidate.current_employer,
                target_title=candidate.current_title,
            )
            all_relationships.extend(relationships)

    # Deduplicate by source URL
    seen_urls = set()
    unique_relationships = []
    for rel in all_relationships:
        if rel.source_url not in seen_urls:
            seen_urls.add(rel.source_url)
            unique_relationships.append(rel)

    # Sort by confidence
    unique_relationships.sort(key=lambda x: x.confidence, reverse=True)

    # Calculate verification status
    high_confidence = [r for r in unique_relationships if r.confidence >= 0.8]
    medium_confidence = [r for r in unique_relationships if 0.6 <= r.confidence < 0.8]

    if len(high_confidence) >= 2:
        status = "VERIFIED"
        score = 0.95
    elif len(high_confidence) >= 1 or len(medium_confidence) >= 2:
        status = "PARTIAL"
        score = 0.7
    elif unique_relationships:
        status = "PARTIAL"
        score = 0.5
    else:
        status = "LIMITED"
        score = 0.2

    # Build disambiguation notes if needed
    disambiguation = None
    if status == "LIMITED":
        disambiguation = (
            f"No verified matches found for {candidate.full_name} at "
            f"{candidate.current_employer}. Output based on role context only."
        )
    elif len(unique_relationships) > 3:
        # Check for potential confusion
        names_found = set(r.person_name for r in unique_relationships)
        if len(names_found) > 1:
            disambiguation = (
                f"Multiple name variations found: {', '.join(names_found)}. "
                f"Verified against {candidate.current_employer}/{candidate.current_title}."
            )

    logger.info(
        f"Verification for {candidate.full_name}: {status} "
        f"({len(unique_relationships)} relationships, score={score})"
    )

    return VerificationResult(
        status=status,
        score=score,
        evidence=unique_relationships[:5],  # Top 5 evidence items
        disambiguation_notes=disambiguation,
    )


def calculate_verification_confidence(verification: VerificationResult) -> dict:
    """Convert verification result to confidence metrics."""
    return {
        "status": verification.status,
        "score": verification.score,
        "evidence_count": len(verification.evidence),
        "top_evidence": (
            verification.evidence[0].relationship_phrase
            if verification.evidence
            else None
        ),
    }
