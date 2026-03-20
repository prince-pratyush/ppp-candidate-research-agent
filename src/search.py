"""Hybrid search stack using Exa for people and Tavily for companies/news.

Key Innovation #1: Right tool for each query type
- Exa: Purpose-built for finding professionals (1B+ LinkedIn profiles)
- Tavily: Better for factual/financial data and news
"""

import asyncio
import logging
from dataclasses import dataclass

from exa_py import Exa
from tavily import TavilyClient

from .config import Settings
from .schemas import CandidateInput, SearchResult, SearchResults

logger = logging.getLogger(__name__)


@dataclass
class SearchConfig:
    """Configuration for a single search operation."""

    query: str
    source: str  # "exa" or "tavily"
    search_type: str  # "career", "candidate_news", "company", "employer_news"
    num_results: int = 5


class ResearchStack:
    """Hybrid search orchestrator: Exa for people, Tavily for companies."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.exa = Exa(api_key=settings.exa_api_key)
        self.tavily = TavilyClient(api_key=settings.tavily_api_key)

    def _build_search_configs(self, candidate: CandidateInput) -> list[SearchConfig]:
        """Build 6 search configurations for a candidate.

        Three parallel career queries give us fan-out coverage so Exa's
        non-deterministic neural search doesn't silently drop prior career data.
        Results are merged by URL before enrichment.
        """
        name = candidate.full_name
        title = candidate.current_title
        employer = candidate.current_employer

        return [
            # Career query 1: current role anchor — confirms identity in current context
            SearchConfig(
                query=f"{name} {title} {employer}",
                source="exa",
                search_type="career",
                num_results=self.settings.exa_results_per_query,
            ),
            # Career query 2: broad career history, no employer constraint
            SearchConfig(
                query=f"{name} Australia funds management career history",
                source="exa",
                search_type="career_history",
                num_results=5,
            ),
            # Career query 3: tier-1 prior employer sweep — catches BlackRock/JPM etc.
            # that may not surface in a current-role-anchored search
            SearchConfig(
                query=(
                    f"{name} BlackRock JPMorgan Goldman Sachs Macquarie UBS "
                    f"Schroders Vanguard BT Financial asset management"
                ),
                source="exa",
                search_type="career_prior",
                num_results=5,
            ),
            SearchConfig(
                query=f"{name} appointed promoted speaker 2024 2025 2026",
                source="exa",
                search_type="candidate_news",
                num_results=5,
            ),
            # Company searches -> Tavily (better for factual/financial data)
            SearchConfig(
                query=f'"{employer}" AUM "assets under management" Australia',
                source="tavily",
                search_type="company",
                num_results=self.settings.tavily_results_per_query,
            ),
            SearchConfig(
                query=f'"{employer}" news 2025 2026 restructure acquisition leadership',
                source="tavily",
                search_type="employer_news",
                num_results=self.settings.tavily_results_per_query,
            ),
        ]

    async def _execute_exa_search(self, config: SearchConfig) -> list[SearchResult]:
        """Execute a search using Exa API."""
        try:
            loop = asyncio.get_running_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.exa.search(
                    query=config.query,
                    type="neural",
                    num_results=config.num_results,
                    contents={"text": {"max_characters": 1500}},
                ),
            )

            results = []
            for result in response.results:
                results.append(
                    SearchResult(
                        title=result.title or "",
                        url=result.url,
                        snippet=result.text[:1000] if result.text else "",
                        source="exa",
                    )
                )
            logger.info(f"Exa search '{config.query[:50]}...' returned {len(results)} results")
            return results

        except Exception as e:
            logger.error(f"Exa search failed: {e}")
            return []

    async def _execute_tavily_search(self, config: SearchConfig) -> list[SearchResult]:
        """Execute a search using Tavily API."""
        try:
            loop = asyncio.get_running_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.tavily.search(
                    query=config.query,
                    max_results=config.num_results,
                    include_raw_content=False,
                ),
            )

            results = []
            for result in response.get("results", []):
                results.append(
                    SearchResult(
                        title=result.get("title", ""),
                        url=result.get("url", ""),
                        snippet=result.get("content", "")[:1000],
                        source="tavily",
                    )
                )
            logger.info(f"Tavily search '{config.query[:50]}...' returned {len(results)} results")
            return results

        except Exception as e:
            logger.error(f"Tavily search failed: {e}")
            return []

    async def _execute_search(self, config: SearchConfig) -> list[SearchResult]:
        """Execute a single search based on source type."""
        if config.source == "exa":
            return await self._execute_exa_search(config)
        else:
            return await self._execute_tavily_search(config)

    async def search_candidate(self, candidate: CandidateInput) -> SearchResults:
        """Execute all 6 searches for a candidate in parallel.

        Three career query variants are merged (URL-deduped) into career_results,
        giving fan-out coverage that reduces dependence on any single Exa query.
        """
        configs = self._build_search_configs(candidate)

        # All 6 run in parallel — same wall time as before
        tasks = [self._execute_search(config) for config in configs]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        processed = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                logger.error(f"Search {configs[i].search_type} failed: {result}")
                processed.append([])
            else:
                processed.append(result)

        # Merge career (idx 0) + career_history (idx 1) + career_prior (idx 2)
        # into a single list, deduped by URL
        seen_urls: set[str] = set()
        career_combined: list = []
        for result_list in processed[:3]:
            for r in result_list:
                if r.url not in seen_urls:
                    career_combined.append(r)
                    seen_urls.add(r.url)

        logger.info(
            f"Career fan-out for {candidate.full_name}: "
            f"{len(processed[0])}+{len(processed[1])}+{len(processed[2])} → "
            f"{len(career_combined)} unique results"
        )

        return SearchResults(
            career_results=career_combined,
            candidate_news_results=processed[3],
            company_results=processed[4],
            employer_news_results=processed[5],
        )

    def get_search_queries(self, candidate: CandidateInput) -> list[dict]:
        """Get search queries for logging purposes."""
        configs = self._build_search_configs(candidate)
        return [{"query": c.query, "source": c.source, "type": c.search_type} for c in configs]


class FallbackSearchStack(ResearchStack):
    """Fallback to Tavily-only if Exa fails."""

    async def _execute_exa_search(self, config: SearchConfig) -> list[SearchResult]:
        """Try Exa first, fallback to Tavily."""
        results = await super()._execute_exa_search(config)
        if not results:
            logger.warning(f"Exa returned no results, falling back to Tavily")
            # Convert to Tavily config
            tavily_config = SearchConfig(
                query=config.query,
                source="tavily",
                search_type=config.search_type,
                num_results=config.num_results,
            )
            return await self._execute_tavily_search(tavily_config)
        return results
