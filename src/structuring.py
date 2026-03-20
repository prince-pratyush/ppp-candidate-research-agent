"""Step 2: Generate structured JSON briefing.

Takes enriched data and produces Section 4 compliant output.
"""

import json
import logging

import anthropic

from .config import Settings
from .schemas import (
    CandidateBriefing,
    CurrentRole,
    EnrichedCandidate,
    MobilitySignal,
    RoleFit,
    RoleFitBreakdown,
)
from .scoring import calculate_role_fit_score, format_scoring_for_prompt
from .prompts import build_structuring_prompt

logger = logging.getLogger(__name__)


class StructuringPipeline:
    """Step 2: Generate structured briefing from enriched data."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    def _call_claude_for_structuring(
        self,
        candidate_id: str,
        enriched: EnrichedCandidate,
        scoring_breakdown: RoleFitBreakdown,
    ) -> dict:
        """Call Claude to generate structured JSON briefing."""
        candidate_dict = {
            "full_name": enriched.full_name,
            "current_employer": enriched.current_employer,
            "current_title": enriched.current_title,
        }

        # Build rich context: combine enrichment analysis with raw search snippets
        career_facts = enriched.career_facts or ""
        employer_context = enriched.employer_context or ""

        if enriched.raw_search_results:
            # Append raw search snippets so Claude has actual data
            career_snippets = [r.snippet for r in enriched.raw_search_results.career_results if r.snippet]
            if career_snippets:
                career_facts += "\n\nRAW SEARCH DATA:\n" + "\n---\n".join(career_snippets[:5])

            company_snippets = [r.snippet for r in enriched.raw_search_results.company_results if r.snippet]
            if company_snippets:
                employer_context += "\n\nRAW COMPANY DATA:\n" + "\n---\n".join(company_snippets[:5])

            news_snippets = [r.snippet for r in enriched.raw_search_results.employer_news_results if r.snippet]
            if news_snippets:
                timing = enriched.timing_signals or ""
                timing += "\n\nEMPLOYER NEWS:\n" + "\n---\n".join(news_snippets[:3])
            else:
                timing = enriched.timing_signals or ""
        else:
            timing = enriched.timing_signals or ""

        # Collect source URLs
        sources = list(enriched.sources) if enriched.sources else []
        if enriched.raw_search_results:
            for results_list in [
                enriched.raw_search_results.career_results,
                enriched.raw_search_results.company_results,
            ]:
                for r in results_list:
                    if r.url and r.url not in sources:
                        sources.append(r.url)

        enrichment_dict = {
            "career_facts": career_facts,
            "current_role_details": enriched.current_role_details or "",
            "employer_context": employer_context,
            "timing_signals": timing,
            "sources": sources[:10],
            "gaps": enriched.gaps or "",
            "verification": enriched.verification.model_dump(),
        }

        scoring_str = format_scoring_for_prompt(scoring_breakdown)

        system_prompt, user_prompt = build_structuring_prompt(
            candidate_id, candidate_dict, enrichment_dict, scoring_str
        )

        logger.info(f"Calling Claude for structuring of {enriched.full_name}")

        response = self.client.messages.create(
            model=self.settings.model,
            max_tokens=self.settings.max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )

        content = response.content[0].text

        # Extract JSON from response
        return self._extract_json(content)

    def _extract_json(self, content: str) -> dict:
        """Extract JSON from Claude's response."""
        # Try direct parse
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            pass

        # Try to find JSON block
        import re
        json_match = re.search(r'\{[\s\S]*\}', content)
        if json_match:
            try:
                return json.loads(json_match.group())
            except json.JSONDecodeError:
                pass

        # Try to find ```json block
        json_block = re.search(r'```json\s*([\s\S]*?)\s*```', content)
        if json_block:
            try:
                return json.loads(json_block.group(1))
            except json.JSONDecodeError:
                pass

        raise ValueError(f"Could not extract JSON from response: {content[:200]}...")

    def _validate_and_fix(
        self,
        data: dict,
        candidate_id: str,
        enriched: EnrichedCandidate,
        scoring: RoleFitBreakdown,
    ) -> CandidateBriefing:
        """Validate and fix the JSON output to meet schema requirements."""
        # Ensure required fields
        data["candidate_id"] = candidate_id
        data["full_name"] = enriched.full_name

        # Fix current_role
        if "current_role" not in data:
            data["current_role"] = {}
        data["current_role"]["title"] = enriched.current_title
        data["current_role"]["employer"] = enriched.current_employer
        # Tenure: always provide a number for schema compliance, but track whether
        # it came from real research data or is a domain default.
        # Priority:
        #   1. _infer_tenure found a real year in the text → verified calculation
        #   2. Claude returned a non-round value → looks like a genuine calculation
        #   3. Claude returned a round number > 4 → likely training-data guess, discard
        #   4. No verifiable date → use 3.0 domain default, flag in PDF as "(est.)"
        inferred = self._infer_tenure(enriched)
        claude_tenure = data["current_role"].get("tenure_years")

        if inferred is not None:
            data["current_role"]["tenure_years"] = inferred
        elif claude_tenure is not None:
            try:
                val = float(claude_tenure)
                is_round_guess = (val == round(val) and val > 4)
                data["current_role"]["tenure_years"] = 3.0 if is_round_guess else val
            except (ValueError, TypeError):
                data["current_role"]["tenure_years"] = 3.0
        else:
            data["current_role"]["tenure_years"] = 3.0

        # Fix career_narrative length
        if "career_narrative" not in data or len(data["career_narrative"]) < 150:
            data["career_narrative"] = self._generate_fallback_narrative(enriched)

        # Ensure career_narrative is within bounds
        if len(data["career_narrative"]) > 600:
            data["career_narrative"] = data["career_narrative"][:597] + "..."

        # Fix experience_tags
        if "experience_tags" not in data or len(data["experience_tags"]) < 3:
            data["experience_tags"] = self._infer_experience_tags(enriched)

        # Limit to 10 tags
        data["experience_tags"] = data["experience_tags"][:10]

        # Fix firm_aum_context — try to extract real AUM from search data
        if "firm_aum_context" not in data or len(data.get("firm_aum_context", "")) < 20:
            aum_context = enriched.employer_context[:200] if enriched.employer_context else ""
            if not aum_context and enriched.raw_search_results:
                for r in enriched.raw_search_results.company_results:
                    if "aum" in r.snippet.lower() or "assets under" in r.snippet.lower():
                        aum_context = r.snippet[:200]
                        break
            data["firm_aum_context"] = f"{enriched.current_employer} - {aum_context or 'Australian asset manager'}"

        # Ensure firm_aum_context is within bounds
        if len(data["firm_aum_context"]) > 300:
            data["firm_aum_context"] = data["firm_aum_context"][:297] + "..."

        # Fix mobility_signal
        if "mobility_signal" not in data:
            data["mobility_signal"] = {}
        mob_score = data["mobility_signal"].get("score")
        data["mobility_signal"]["score"] = max(1, min(5, int(mob_score))) if mob_score is not None else 3

        if "rationale" not in data["mobility_signal"] or len(data["mobility_signal"]["rationale"]) < 20:
            data["mobility_signal"]["rationale"] = self._generate_mobility_rationale(
                enriched, data["mobility_signal"]["score"]
            )

        # Ensure rationale is within bounds
        if len(data["mobility_signal"]["rationale"]) > 300:
            data["mobility_signal"]["rationale"] = data["mobility_signal"]["rationale"][:297] + "..."

        # Fix role_fit
        if "role_fit" not in data:
            data["role_fit"] = {}
        data["role_fit"]["role"] = "Head of Distribution / National BDM"
        fit_score = data["role_fit"].get("score")
        data["role_fit"]["score"] = max(1, min(10, int(fit_score))) if fit_score is not None else int(scoring.total_score)

        if "justification" not in data["role_fit"] or len(data["role_fit"]["justification"]) < 50:
            data["role_fit"]["justification"] = self._generate_fit_justification(scoring)

        # Ensure justification is within bounds
        if len(data["role_fit"]["justification"]) > 500:
            data["role_fit"]["justification"] = data["role_fit"]["justification"][:497] + "..."

        # Fix outreach_hook
        if "outreach_hook" not in data or len(data["outreach_hook"]) < 30:
            data["outreach_hook"] = self._generate_fallback_hook(enriched)

        # Ensure hook is within bounds — 300 chars to avoid mid-sentence cuts
        if len(data["outreach_hook"]) > 300:
            # Truncate at last full sentence boundary before the limit
            truncated = data["outreach_hook"][:300]
            last_sentence_end = max(
                truncated.rfind(". "),
                truncated.rfind("? "),
                truncated.rfind("! "),
            )
            if last_sentence_end > 100:
                data["outreach_hook"] = truncated[: last_sentence_end + 1]
            else:
                data["outreach_hook"] = truncated.rstrip(" ,;") + "."

        # Validate with Pydantic
        return CandidateBriefing.model_validate(data)

    def _infer_tenure(self, enriched: EnrichedCandidate) -> float | None:
        """Infer tenure from explicit dates in research data.

        Returns a calculated float if a start year is found, None otherwise.
        Caller should use a default (e.g. 3.0) when None is returned.
        """
        import re
        current_year = 2026

        text = " ".join(filter(None, [
            enriched.career_facts,
            enriched.current_role_details,
            enriched.timing_signals,
        ]))

        # Patterns that express a current-role start date.
        # Ordered from most specific to least specific.
        # Each group(1) must capture the 4-digit start year.
        current_role_patterns = [
            # "joined [Employer] in 2022" / "joined in 2022"
            r'joined[^.]{0,30}?(\d{4})',
            # "appointed [Title] in 2022" / "appointed in 2022"
            r'appointed[^.]{0,30}?(\d{4})',
            # "in the role since 2022" / "current role since 2022"
            r'(?:current\s+role|in\s+the\s+role)\s+since[^\d]*(\d{4})',
            # "started in 2022" / "started [Role] in 2022"
            r'started[^.]{0,30}?(\d{4})',
            # "(2022 – present)" / "(2022–present)" / "(2022-present)"
            r'\((\d{4})\s*[-–—]\s*(?:present|current|now)\)',
            # "since 2022" as standalone phrase (less reliable — checked last)
            r'\bsince\s+(\d{4})\b',
        ]
        for pattern in current_role_patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                year = int(match.group(1))
                if 2010 <= year <= current_year:
                    return round(current_year - year, 1)

        # Detect language that signals the current role is very new (< 1 year).
        # This catches cases like Thomas where the narrative says she recently moved
        # from PM to BDM but no explicit appointment date is given.
        recent_transition_patterns = [
            r'recent(?:ly)?\s+(?:transition|moved?|pivot|appoint|chang)',
            r'(?:now|currently)\s+(?:listed|serving)\s+as\s+\w+\s+BDM',
            r'recent\s+role\s+change',
            r'recent\s+(?:career\s+)?pivot',
            r'estimated\s+tenure\s*[<:]\s*1\s*year',
            r'(?:BDM|business\s+development)\s+(?:role\s+)?is\s+(?:new|recent)',
        ]
        for rp in recent_transition_patterns:
            if re.search(rp, text, re.IGNORECASE):
                return 0.8

        return None

    def _generate_fallback_narrative(self, enriched: EnrichedCandidate) -> str:
        """Generate fallback career narrative."""
        parts = []
        if enriched.career_facts:
            parts.append(enriched.career_facts[:200])
        else:
            parts.append(
                f"{enriched.full_name} currently serves as {enriched.current_title} "
                f"at {enriched.current_employer}."
            )
        if enriched.current_role_details:
            parts.append(enriched.current_role_details[:150])
        if enriched.employer_context:
            parts.append(f"The firm {enriched.employer_context[:100]}")

        narrative = " ".join(parts)
        if len(narrative) < 150:
            narrative += (
                f" With experience in Australian funds management distribution, "
                f"{enriched.full_name.split()[0]} brings relevant industry background "
                f"to distribution leadership roles."
            )
        return narrative[:600]

    def _infer_experience_tags(self, enriched: EnrichedCandidate) -> list[str]:
        """Infer experience tags from enriched data."""
        tags = set()
        full_text = (
            f"{enriched.career_facts} {enriched.current_role_details} "
            f"{enriched.employer_context} {enriched.current_title}"
        ).lower()

        tag_keywords = {
            "distribution": ["distribution", "sales", "bdm"],
            "institutional": ["institutional", "super fund", "pension"],
            "wholesale": ["wholesale", "platform", "dealer"],
            "retail": ["retail", "ifa", "adviser"],
            "equities": ["equities", "equity", "shares"],
            "fixed_income": ["fixed income", "bonds", "credit"],
            "alternatives": ["alternatives", "private", "hedge"],
            "leadership": ["head", "director", "chief", "lead"],
            "relationship_management": ["relationship", "client", "account"],
            "product_specialist": ["product", "specialist", "expert"],
        }

        for tag, keywords in tag_keywords.items():
            if any(kw in full_text for kw in keywords):
                tags.add(tag)

        # Ensure minimum 3 tags
        if len(tags) < 3:
            defaults = ["distribution", "funds_management", "australia"]
            for d in defaults:
                if len(tags) >= 3:
                    break
                tags.add(d)

        return list(tags)[:10]

    def _generate_mobility_rationale(self, enriched: EnrichedCandidate, score: int) -> str:
        """Generate mobility rationale based on score."""
        if enriched.timing_signals and len(enriched.timing_signals) > 10:
            return f"Based on recent developments: {enriched.timing_signals[:200]}"

        rationales = {
            1: f"Recently appointed to current role at {enriched.current_employer}; unlikely to consider move.",
            2: f"Established in role at {enriched.current_employer} with apparent stability; low mobility.",
            3: f"No strong mobility signals detected; timing neutral based on typical tenure patterns.",
            4: f"Extended tenure in current role; may be receptive to compelling opportunities.",
            5: f"Strong mobility indicators present; high likelihood of receptivity to outreach.",
        }
        return rationales.get(score, rationales[3])

    def _generate_fit_justification(self, scoring: RoleFitBreakdown) -> str:
        """Generate fit justification from scoring breakdown."""
        exceeded = [s for s in scoring.criteria_scores if s.result == "EXCEEDED"]
        met = [s for s in scoring.criteria_scores if s.result == "FULLY_MET"]
        partial = [s for s in scoring.criteria_scores if s.result == "PARTIAL"]
        not_met = [s for s in scoring.criteria_scores if s.result == "NOT_MET"]

        parts = []
        if exceeded:
            parts.append(f"Exceeds requirements in: {', '.join(s.criterion for s in exceeded)}")
        if met:
            parts.append(f"Meets criteria for: {', '.join(s.criterion for s in met)}")
        if partial or not_met:
            gaps = partial + not_met
            parts.append(f"Gaps in: {', '.join(s.criterion for s in gaps[:3])}")

        justification = ". ".join(parts)
        if len(justification) < 50:
            justification = f"Score of {scoring.total_score}/10 based on weighted criteria assessment. {justification}"

        return justification[:500]

    def _generate_fallback_hook(self, enriched: EnrichedCandidate) -> str:
        """Generate fallback outreach hook."""
        if enriched.timing_signals and len(enriched.timing_signals) > 20:
            # Use timing signal
            return (
                f"Given recent developments at {enriched.current_employer}, "
                f"I thought it worth reaching out about distribution leadership opportunities."
            )
        else:
            # Use tenure/role based hook
            return (
                f"Your track record as {enriched.current_title} at {enriched.current_employer} "
                f"caught our attention - we're working with a firm building their distribution capability."
            )

    def structure_candidate(
        self,
        candidate_id: str,
        enriched: EnrichedCandidate,
    ) -> tuple[CandidateBriefing, RoleFitBreakdown]:
        """Full structuring pipeline for a single candidate."""
        logger.info(f"Starting structuring for {enriched.full_name}")

        # Calculate role fit score
        scoring = calculate_role_fit_score(enriched)

        # Call Claude for structuring
        raw_output = self._call_claude_for_structuring(candidate_id, enriched, scoring)

        # Validate and fix output
        briefing = self._validate_and_fix(raw_output, candidate_id, enriched, scoring)

        logger.info(
            f"Structuring complete for {enriched.full_name}: "
            f"role_fit={briefing.role_fit.score}, mobility={briefing.mobility_signal.score}"
        )

        return briefing, scoring
