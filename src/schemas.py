"""Pydantic schemas for input/output validation.

Implements strict Section 4 compliance for output.json plus internal schemas
for verification, scoring, and enrichment.
"""

from typing import Optional
from pydantic import BaseModel, Field


# =============================================================================
# INPUT SCHEMAS
# =============================================================================


class CandidateInput(BaseModel):
    """Input candidate from CSV."""

    full_name: str = Field(..., min_length=1)
    current_employer: str = Field(..., min_length=1)
    current_title: str = Field(..., min_length=1)
    linkedin_url: Optional[str] = None


# =============================================================================
# VERIFICATION SCHEMAS (Key Innovation #2)
# =============================================================================


class EntityRelationship(BaseModel):
    """Machine-readable proof of person-company relationship."""

    person_name: str
    title: Optional[str] = None
    company: str
    relationship_phrase: str  # The exact text that proves the relationship
    source_url: str
    confidence: float = Field(..., ge=0.0, le=1.0)


class VerificationResult(BaseModel):
    """Verification status with auditable evidence."""

    status: str = Field(..., pattern=r"^(VERIFIED|PARTIAL|LIMITED)$")
    score: float = Field(..., ge=0.0, le=1.0)
    evidence: list[EntityRelationship] = Field(default_factory=list)
    disambiguation_notes: Optional[str] = None


# =============================================================================
# SCORING SCHEMAS (Key Innovation #3)
# =============================================================================


class CriterionScore(BaseModel):
    """Score for a single criterion with evidence."""

    criterion: str
    weight: float = Field(..., ge=0.0, le=1.0)
    result: str = Field(..., pattern=r"^(EXCEEDED|FULLY_MET|PARTIAL|NOT_MET)$")
    points: float
    max_points: float
    evidence: str


class RoleFitBreakdown(BaseModel):
    """Weighted scoring breakdown for transparency."""

    total_score: float = Field(..., ge=1.0, le=10.0)
    criteria_scores: list[CriterionScore]
    summary: str


# =============================================================================
# ENRICHMENT SCHEMAS (Internal)
# =============================================================================


class SearchResult(BaseModel):
    """Individual search result from Exa or Tavily."""

    title: str
    url: str
    snippet: str
    source: str = Field(..., pattern=r"^(exa|tavily)$")


class SearchResults(BaseModel):
    """Combined search results from all sources."""

    career_results: list[SearchResult] = Field(default_factory=list)
    candidate_news_results: list[SearchResult] = Field(default_factory=list)
    company_results: list[SearchResult] = Field(default_factory=list)
    employer_news_results: list[SearchResult] = Field(default_factory=list)


class EnrichedCandidate(BaseModel):
    """Internal enrichment data before structuring."""

    full_name: str
    current_employer: str
    current_title: str

    # Research findings
    career_facts: str
    current_role_details: str
    employer_context: str
    timing_signals: str
    sources: list[str]
    gaps: str

    # Verification
    verification: VerificationResult

    # Raw search data for audit
    raw_search_results: SearchResults


# =============================================================================
# OUTPUT SCHEMAS (Section 4 Compliance - STRICT)
# =============================================================================


class CurrentRole(BaseModel):
    """Current role details."""

    title: str = Field(..., min_length=1)
    employer: str = Field(..., min_length=1)
    tenure_years: float = Field(3.0, ge=0, le=50)


class MobilitySignal(BaseModel):
    """Mobility assessment."""

    score: int = Field(..., ge=1, le=5)
    rationale: str = Field(..., min_length=20, max_length=300)


class RoleFit(BaseModel):
    """Role fit assessment."""

    role: str = Field(default="Head of Distribution / National BDM")
    score: int = Field(..., ge=1, le=10)
    justification: str = Field(..., min_length=50, max_length=500)


class CandidateBriefing(BaseModel):
    """Final candidate briefing for output.json."""

    candidate_id: str = Field(..., pattern=r"^candidate_\d+$")
    full_name: str
    current_role: CurrentRole
    career_narrative: str = Field(..., min_length=150, max_length=600)
    experience_tags: list[str] = Field(..., min_length=3, max_length=10)
    firm_aum_context: str = Field(..., min_length=20, max_length=300)
    mobility_signal: MobilitySignal
    role_fit: RoleFit
    outreach_hook: str = Field(..., min_length=30, max_length=250)


class OutputFile(BaseModel):
    """Root schema for output.json."""

    candidates: list[CandidateBriefing] = Field(..., min_length=1)


# =============================================================================
# RESEARCH LOG SCHEMAS (Audit Trail)
# =============================================================================


class CandidateResearchLog(BaseModel):
    """Research log entry for a single candidate."""

    candidate_id: str
    full_name: str
    searches_performed: list[dict]  # Query, source, result count
    verification: VerificationResult
    scoring_breakdown: Optional[RoleFitBreakdown] = None
    processing_time_seconds: float
    timestamp: str


class ResearchLog(BaseModel):
    """Full research log for audit trail."""

    run_id: str
    started_at: str
    completed_at: str
    total_candidates: int
    candidates: list[CandidateResearchLog]


# =============================================================================
# CONFIDENCE SCHEMAS
# =============================================================================


class FieldConfidence(BaseModel):
    """Confidence score for a single field."""

    score: float = Field(..., ge=0.0, le=1.0)
    basis: str = Field(..., pattern=r"^(verified|inferred|estimated)$")
    sources: list[str] = Field(default_factory=list)


class CandidateConfidence(BaseModel):
    """Confidence scores for all fields of a candidate."""

    overall: float = Field(..., ge=0.0, le=1.0)
    career_narrative: FieldConfidence
    tenure_years: FieldConfidence
    firm_aum_context: FieldConfidence
    mobility_signal: FieldConfidence
    role_fit: FieldConfidence
