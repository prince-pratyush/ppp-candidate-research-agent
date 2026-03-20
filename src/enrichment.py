"""Step 1: Multi-phase research and enrichment.

Orchestrates search, verification, and Claude synthesis.
"""

import json
import logging

import anthropic

from .config import Settings
from .schemas import CandidateInput, EnrichedCandidate, SearchResults, VerificationResult
from .search import ResearchStack
from .verification import verify_candidate
from .prompts import build_enrichment_prompt

logger = logging.getLogger(__name__)


class EnrichmentPipeline:
    """Step 1 of the two-step pipeline: Research and enrich candidate data."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.search_stack = ResearchStack(settings)
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    async def search_and_verify(
        self, candidate: CandidateInput
    ) -> tuple[SearchResults, VerificationResult]:
        """Execute searches and verify candidate identity."""
        # Execute all searches in parallel
        search_results = await self.search_stack.search_candidate(candidate)

        # Verify candidate identity from search results
        verification = verify_candidate(candidate, search_results)

        return search_results, verification

    def _call_claude_for_enrichment(
        self,
        candidate: CandidateInput,
        search_results: SearchResults,
        verification: VerificationResult,
    ) -> dict:
        """Call Claude to synthesize search results into structured enrichment."""
        # Convert to dicts for prompt building
        candidate_dict = candidate.model_dump()
        search_dict = {
            "career_results": [r.model_dump() for r in search_results.career_results],
            "candidate_news_results": [r.model_dump() for r in search_results.candidate_news_results],
            "company_results": [r.model_dump() for r in search_results.company_results],
            "employer_news_results": [r.model_dump() for r in search_results.employer_news_results],
        }
        verification_dict = verification.model_dump()

        system_prompt, user_prompt = build_enrichment_prompt(
            candidate_dict, search_dict, verification_dict
        )

        logger.info(f"Calling Claude for enrichment of {candidate.full_name}")

        response = self.client.messages.create(
            model=self.settings.model,
            max_tokens=self.settings.max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )

        # Parse response
        content = response.content[0].text

        # Extract structured sections from response
        enrichment = self._parse_enrichment_response(content)
        return enrichment

    def _parse_enrichment_response(self, response: str) -> dict:
        """Parse Claude's enrichment response into structured data."""
        import re

        # Try JSON first
        try:
            if response.strip().startswith("{"):
                return json.loads(response)
        except json.JSONDecodeError:
            pass

        # Try to find JSON block in response
        json_match = re.search(r'```json\s*([\s\S]*?)\s*```', response)
        if json_match:
            try:
                return json.loads(json_match.group(1))
            except json.JSONDecodeError:
                pass

        json_match = re.search(r'\{[\s\S]*\}', response)
        if json_match:
            try:
                return json.loads(json_match.group())
            except json.JSONDecodeError:
                pass

        # Robust section-based parsing with flexible header detection
        sections = {
            "career_facts": "",
            "current_role_details": "",
            "employer_context": "",
            "timing_signals": "",
            "sources": [],
            "gaps": "",
        }

        section_patterns = {
            "career_facts": r"career|history|background|experience|professional",
            "current_role_details": r"current\s*role|role\s*detail|position|responsibilities",
            "employer_context": r"employer|company|firm|aum|assets\s*under",
            "timing_signals": r"timing|signal|mobility|news|recent|development",
            "sources": r"source|reference|url|citation",
            "gaps": r"gap|missing|limitation|not\s*found|unverified|could\s*not",
        }

        current_section = None
        lines = response.split("\n")

        for line in lines:
            line_stripped = line.strip()
            if not line_stripped:
                continue

            line_lower = line_stripped.lower()
            is_header = (
                line_stripped.startswith("#")
                or line_stripped.startswith("**")
                or (line_stripped.endswith(":") and len(line_stripped) < 80)
                or (line_stripped.endswith(":**") and len(line_stripped) < 80)
            )

            if is_header:
                for section, pattern in section_patterns.items():
                    if re.search(pattern, line_lower):
                        current_section = section
                        break
            elif current_section:
                clean = re.sub(r'\*\*|#{1,3}\s*', '', line_stripped).strip()
                if not clean:
                    continue
                if current_section == "sources":
                    urls = re.findall(r'https?://[^\s<>"{}|\\^`\[\]]+', clean)
                    sections["sources"].extend(urls)
                    if not urls and clean:
                        sections["sources"].append(clean)
                else:
                    sections[current_section] += clean + " "

        for key in sections:
            if isinstance(sections[key], str):
                sections[key] = sections[key].strip()

        # If parsing still produced empty sections, use the full response as career_facts
        total_text = sum(len(v) for v in sections.values() if isinstance(v, str))
        if total_text < 100 and len(response) > 100:
            sections["career_facts"] = response[:2000]

        return sections

    # Terms that indicate a snippet is about the financial services industry.
    # At least ONE must appear for the snippet to be accepted into career_facts.
    _FS_INDUSTRY_TERMS = [
        "financial", "fund", "asset management", "investment", "wealth",
        "super", "superannuation", "pension", "equity", "equities",
        "fixed income", "portfolio", "distribution", "bdm", "wholesale",
        "institutional", "adviser", "advisor", "platform", "broker",
        "securities", "capital", "insurance", "annuity", "managed",
        "aum", "unit trust", "listed investment", "etf",
    ]

    # Terms that signal the snippet is about a different industry entirely.
    # If ANY of these appear without accompanying FS terms, the snippet is rejected.
    _NON_FS_RED_FLAGS = [
        "toy", "retail store", "grocery", "supermarket", "restaurant",
        "hotel", "hospitality", "airline", "construction", "mining",
        "pharmaceutical", "hospital", "nursing", "teaching", "university professor",
        "software engineer", "it manager", "developer",
    ]

    # Tier-1 employer names to watch for in search snippets.
    # When Claude leaves career_facts empty, we scan snippets for these.
    _TIER1_EMPLOYERS = [
        "blackrock", "jpmorgan", "jp morgan", "goldman sachs", "macquarie",
        "ubs", "morgan stanley", "schroders", "vanguard", "man group", "gsfm",
        "bt financial", "bt investment", "colonial first state", "cfs",
        "amp capital", "perpetual", "pendal", "magellan", "platinum asset",
        "barrenjoey", "janus henderson", "invesco", "franklin templeton",
        "state street", "northern trust", "dimensional", "pimco",
        "mercer", "russell investments", "willis towers",
    ]

    def _inject_career_fallback(
        self,
        enrichment: dict,
        candidate: CandidateInput,
        search_results: SearchResults,
    ) -> dict:
        """Deterministic safety net: if Claude left career_facts empty, scan raw
        search snippets for any mention of the candidate's name alongside career
        signals and inject them directly.

        This prevents LLM over-caution (e.g. "may be a different person") from
        silently discarding search data that was actually found. The injected text
        is explicitly labelled uncertain so downstream Claude handles it correctly.
        """
        if enrichment.get("career_facts", "").strip():
            return enrichment  # Already populated — nothing to do

        last_name = candidate.full_name.split()[-1].lower()
        full_name_lower = candidate.full_name.lower()

        career_signals = [
            "joined", "left", "appointed", "promoted", "years at", "previously",
            "head of", "director", "manager", "portfolio manager", "career",
            "departed", "returned", "prior to", "before joining",
        ]

        found: list[str] = []
        for result in search_results.career_results:
            snippet = (result.snippet or "").strip()
            if not snippet:
                continue
            snippet_lower = snippet.lower()

            # Must mention the candidate's surname (or full name)
            if last_name not in snippet_lower and full_name_lower not in snippet_lower:
                continue

            has_employer = any(e in snippet_lower for e in self._TIER1_EMPLOYERS)
            has_signal = any(t in snippet_lower for t in career_signals)

            if not (has_employer or has_signal):
                continue

            # Industry sanity check — reject snippets describing unrelated industries
            # to prevent wrong-person contamination (e.g., a different Cathy Hales
            # who worked in retail).
            has_fs_context = any(t in snippet_lower for t in self._FS_INDUSTRY_TERMS)
            has_non_fs_flag = any(t in snippet_lower for t in self._NON_FS_RED_FLAGS)
            if has_non_fs_flag and not has_fs_context:
                logger.info(
                    f"Career fallback skipping non-FS snippet for {candidate.full_name}: "
                    f"{snippet[:80]!r}"
                )
                continue

            found.append(f"[Source: {result.title}]\n{snippet[:500]}")

        if found:
            injected = (
                "SEARCH DATA — career history found but attribution uncertain. "
                "Use 'search results suggest' language. Do NOT add additional identity "
                "disclaimers — the uncertainty is already captured in that phrase.\n\n"
                + "\n\n---\n\n".join(found[:4])
            )
            enrichment["career_facts"] = injected
            logger.info(
                f"Career fallback injected {len(found)} snippets for "
                f"{candidate.full_name} (Claude left career_facts empty)"
            )
        else:
            logger.info(
                f"Career fallback found nothing for {candidate.full_name} "
                f"— career_facts genuinely empty"
            )

        return enrichment

    def enrich_from_search(
        self,
        candidate: CandidateInput,
        search_results: SearchResults,
        verification: VerificationResult,
    ) -> EnrichedCandidate:
        """Claude synthesis step only — search results supplied externally.

        Separating this from search_and_verify lets agent.py cache raw search
        results independently of enrichment, so --no-cache re-runs Claude
        synthesis against the same (already-cached) search data.
        """
        enrichment_data = self._call_claude_for_enrichment(
            candidate, search_results, verification
        )

        # Deterministic fallback: if Claude discarded search data, recover it
        enrichment_data = self._inject_career_fallback(
            enrichment_data, candidate, search_results
        )

        enriched = EnrichedCandidate(
            full_name=candidate.full_name,
            current_employer=candidate.current_employer,
            current_title=candidate.current_title,
            career_facts=enrichment_data.get("career_facts", ""),
            current_role_details=enrichment_data.get("current_role_details", ""),
            employer_context=enrichment_data.get("employer_context", ""),
            timing_signals=enrichment_data.get("timing_signals", ""),
            sources=enrichment_data.get("sources", []),
            gaps=enrichment_data.get("gaps", ""),
            verification=verification,
            raw_search_results=search_results,
        )

        logger.info(
            f"Enrichment complete for {candidate.full_name}: "
            f"verification={verification.status}, sources={len(enriched.sources)}"
        )

        return enriched

    async def enrich_candidate(self, candidate: CandidateInput) -> EnrichedCandidate:
        """Full enrichment pipeline: search + verify + Claude synthesis."""
        logger.info(f"Starting enrichment for {candidate.full_name}")
        search_results, verification = await self.search_and_verify(candidate)
        return self.enrich_from_search(candidate, search_results, verification)

    def get_search_log(self, candidate: CandidateInput) -> list[dict]:
        """Get search queries for logging."""
        return self.search_stack.get_search_queries(candidate)
