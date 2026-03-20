"""Main orchestrator for the candidate research agent.

Coordinates the full pipeline: search → verify → enrich → score → structure.
"""

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime
from pathlib import Path

import pandas as pd

from .batch import BatchProcessor
from .cache import CacheManager
from .config import Settings, get_settings
from .confidence import calculate_field_confidence
from .enrichment import EnrichmentPipeline
from .schemas import (
    CandidateBriefing,
    CandidateInput,
    CandidateResearchLog,
    OutputFile,
    ResearchLog,
)
from .structuring import StructuringPipeline

logger = logging.getLogger(__name__)


class CandidateResearchAgent:
    """Main agent orchestrator."""

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.settings.ensure_dirs()

        self.enrichment = EnrichmentPipeline(self.settings)
        self.structuring = StructuringPipeline(self.settings)
        self.cache = CacheManager(self.settings)

        self._run_id = str(uuid.uuid4())[:8]
        self._research_logs: list[CandidateResearchLog] = []

    async def process_candidate(
        self,
        candidate: CandidateInput,
        candidate_id: str,
        use_cache: bool = True,
        use_search_cache: bool = True,
    ) -> dict:
        """Process a single candidate through the full pipeline.

        use_cache:        bypass enrichment/briefing cache when False (--no-cache)
        use_search_cache: bypass raw search result cache when False (--fresh-search)
        """
        start_time = time.time()

        # Check briefing cache first (fastest path)
        if use_cache:
            cached = self.cache.get_briefing(
                candidate_id,
                candidate.full_name,
                candidate.current_employer,
                candidate.current_title,
            )
            if cached:
                logger.info(f"Using cached result for {candidate.full_name}")
                return cached

        # Step 1a: Get search results — from cache or live API
        logger.info(f"Step 1: Enriching {candidate.full_name}")
        from .schemas import SearchResults
        from .verification import verify_candidate

        search_results = None
        if use_search_cache:
            cached_search = self.cache.get_search_results(
                candidate_id,
                candidate.full_name,
                candidate.current_employer,
                candidate.current_title,
            )
            if cached_search:
                try:
                    search_results = SearchResults.model_validate(cached_search)
                except Exception:
                    search_results = None

        if search_results is None:
            # Live search — run all 6 parallel queries
            search_results, _ = await self.enrichment.search_and_verify(candidate)
            # Save to search cache for future --no-cache runs
            self.cache.save_search_results(
                candidate_id,
                candidate.full_name,
                candidate.current_employer,
                candidate.current_title,
                search_results.model_dump(),
            )

        # Step 1b: Verify + Claude synthesis (always runs when use_cache=False)
        verification = verify_candidate(candidate, search_results)
        enriched = self.enrichment.enrich_from_search(candidate, search_results, verification)

        # Cache enrichment
        self.cache.save_enrichment(
            candidate_id,
            candidate.full_name,
            candidate.current_employer,
            candidate.current_title,
            enriched.model_dump(),
        )

        # Step 2: Structuring
        logger.info(f"Step 2: Structuring {candidate.full_name}")
        briefing, scoring = self.structuring.structure_candidate(candidate_id, enriched)

        # Calculate confidence
        confidence = calculate_field_confidence(enriched, briefing, scoring)

        # Build result
        result = {
            "briefing": briefing.model_dump(),
            "scoring": scoring.model_dump(),
            "confidence": confidence.model_dump(),
            "enriched": enriched.model_dump(),
        }

        # Cache result
        self.cache.save_briefing(
            candidate_id,
            candidate.full_name,
            candidate.current_employer,
            candidate.current_title,
            briefing.model_dump(),
            scoring.model_dump(),
            confidence.model_dump(),
        )

        # Build research log entry
        processing_time = time.time() - start_time
        log_entry = CandidateResearchLog(
            candidate_id=candidate_id,
            full_name=candidate.full_name,
            searches_performed=self.enrichment.get_search_log(candidate),
            verification=enriched.verification,
            scoring_breakdown=scoring,
            processing_time_seconds=round(processing_time, 2),
            timestamp=datetime.now().isoformat(),
        )
        self._research_logs.append(log_entry)

        logger.info(
            f"Completed {candidate.full_name} in {processing_time:.1f}s "
            f"(fit={briefing.role_fit.score}, confidence={confidence.overall:.0%})"
        )

        return result

    async def process_csv(
        self,
        csv_path: str | Path,
        output_path: str | Path = "output.json",
        use_cache: bool = True,
        use_search_cache: bool = True,
        progress_callback=None,
    ) -> tuple[OutputFile, ResearchLog]:
        """Process all candidates from a CSV file."""
        csv_path = Path(csv_path)
        output_path = Path(output_path)

        logger.info(f"Processing candidates from {csv_path}")
        start_time = datetime.now()

        # Load CSV
        df = pd.read_csv(csv_path)
        candidates = []
        for _, row in df.iterrows():
            candidates.append(
                CandidateInput(
                    full_name=row["full_name"],
                    current_employer=row["current_employer"],
                    current_title=row["current_title"],
                    linkedin_url=row.get("linkedin_url"),
                )
            )

        logger.info(f"Loaded {len(candidates)} candidates")

        # Create batch processor
        async def process_func(candidate: CandidateInput, candidate_id: str) -> dict:
            return await self.process_candidate(
                candidate, candidate_id, use_cache, use_search_cache
            )

        processor = BatchProcessor(
            self.settings,
            process_func,
            max_concurrent=self.settings.max_concurrent_candidates,
        )

        if progress_callback:
            processor.set_progress_callback(progress_callback)

        # Process batch
        results, errors = await processor.process_batch(candidates)

        # Build output
        briefings = []
        for i in range(len(candidates)):
            candidate_id = f"candidate_{i + 1}"
            if candidate_id in results:
                briefings.append(
                    CandidateBriefing.model_validate(results[candidate_id]["briefing"])
                )
            else:
                logger.warning(f"No result for {candidate_id}")

        output = OutputFile(candidates=briefings)

        # Save output.json
        with open(output_path, "w") as f:
            json.dump(output.model_dump(), f, indent=2)
        logger.info(f"Saved output to {output_path}")

        # Build research log
        research_log = ResearchLog(
            run_id=self._run_id,
            started_at=start_time.isoformat(),
            completed_at=datetime.now().isoformat(),
            total_candidates=len(candidates),
            candidates=self._research_logs,
        )

        # Save research_log.json (preserve existing if this was a fully-cached run)
        log_path = output_path.parent / "research_log.json"
        if self._research_logs:
            with open(log_path, "w") as f:
                json.dump(research_log.model_dump(), f, indent=2, default=str)
            logger.info(f"Saved research log to {log_path}")
        elif log_path.exists():
            logger.info(f"Using existing research log (cached run)")
        else:
            with open(log_path, "w") as f:
                json.dump(research_log.model_dump(), f, indent=2, default=str)

        return output, research_log

    def clear_cache(self, include_search: bool = False) -> None:
        """Clear enrichment/briefing cache. Pass include_search=True for full wipe."""
        self.cache.clear(include_search=include_search)
        logger.info("Cache cleared")

    def get_cache_stats(self) -> dict:
        """Get cache statistics."""
        return self.cache.get_stats()


def load_candidates_from_csv(csv_path: str | Path) -> list[CandidateInput]:
    """Load candidates from CSV file."""
    df = pd.read_csv(csv_path)
    return [
        CandidateInput(
            full_name=row["full_name"],
            current_employer=row["current_employer"],
            current_title=row["current_title"],
            linkedin_url=row.get("linkedin_url"),
        )
        for _, row in df.iterrows()
    ]


async def run_agent(
    csv_path: str = "candidates.csv",
    output_path: str = "output.json",
    use_cache: bool = True,
) -> tuple[OutputFile, ResearchLog]:
    """Convenience function to run the agent."""
    agent = CandidateResearchAgent()
    return await agent.process_csv(csv_path, output_path, use_cache)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    asyncio.run(run_agent())
