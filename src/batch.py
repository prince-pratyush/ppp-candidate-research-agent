"""Batch processing for scalability.

Key Innovation #4: Batch processing with employer cache and rate limiting.
"""

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from tavily import TavilyClient

from .config import Settings
from .schemas import CandidateInput

logger = logging.getLogger(__name__)


@dataclass
class BatchProgress:
    """Track batch processing progress."""

    total: int
    completed: int = 0
    failed: int = 0
    current_candidate: str | None = None
    current_step: str | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def percentage(self) -> float:
        return (self.completed / self.total * 100) if self.total > 0 else 0


class EmployerCache:
    """Shared cache for employer data across candidates.

    Avoids redundant API calls when multiple candidates work at the same firm.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.tavily = TavilyClient(api_key=settings.tavily_api_key)
        self._cache: dict[str, dict] = {}
        self._lock = asyncio.Lock()

    def _normalize_employer(self, employer: str) -> str:
        """Normalize employer name for cache key."""
        return employer.lower().strip().replace(" limited", "").replace(" ltd", "")

    async def get_employer_data(self, employer: str) -> dict | None:
        """Get cached employer data."""
        key = self._normalize_employer(employer)
        async with self._lock:
            return self._cache.get(key)

    async def set_employer_data(self, employer: str, data: dict) -> None:
        """Cache employer data."""
        key = self._normalize_employer(employer)
        async with self._lock:
            self._cache[key] = data
            logger.info(f"Cached employer data for {employer}")

    async def batch_lookup_employers(self, employers: list[str]) -> dict[str, dict]:
        """Batch lookup unique employers.

        Only makes API calls for employers not already cached.
        """
        unique = list(set(self._normalize_employer(e) for e in employers))
        to_lookup = [e for e in unique if e not in self._cache]

        if not to_lookup:
            logger.info(f"All {len(unique)} employers cached")
            return {e: self._cache.get(self._normalize_employer(e), {}) for e in employers}

        logger.info(f"Looking up {len(to_lookup)} uncached employers")

        # Lookup in parallel with rate limiting
        semaphore = asyncio.Semaphore(3)

        async def lookup_one(employer: str) -> tuple[str, dict]:
            async with semaphore:
                try:
                    loop = asyncio.get_running_loop()
                    result = await loop.run_in_executor(
                        None,
                        lambda: self.tavily.search(
                            query=f'"{employer}" AUM "assets under management" Australia',
                            max_results=3,
                        ),
                    )
                    data = {
                        "results": result.get("results", []),
                        "timestamp": datetime.now().isoformat(),
                    }
                    await self.set_employer_data(employer, data)
                    return employer, data
                except Exception as e:
                    logger.error(f"Failed to lookup {employer}: {e}")
                    return employer, {}

        tasks = [lookup_one(e) for e in to_lookup]
        await asyncio.gather(*tasks)

        # Return data for all requested employers
        return {e: self._cache.get(self._normalize_employer(e), {}) for e in employers}

    def get_stats(self) -> dict:
        """Get cache statistics."""
        return {
            "cached_employers": len(self._cache),
            "employers": list(self._cache.keys()),
        }


class BatchProcessor:
    """Process multiple candidates efficiently."""

    def __init__(
        self,
        settings: Settings,
        process_func: Callable,
        max_concurrent: int = 3,
    ):
        self.settings = settings
        self.process_func = process_func
        self.max_concurrent = max_concurrent
        self.employer_cache = EmployerCache(settings)
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._progress = BatchProgress(total=0)
        self._progress_callback: Callable[[BatchProgress], None] | None = None

    def set_progress_callback(self, callback: Callable[[BatchProgress], None]) -> None:
        """Set callback for progress updates."""
        self._progress_callback = callback

    def _update_progress(self, **kwargs) -> None:
        """Update progress and notify callback."""
        for key, value in kwargs.items():
            setattr(self._progress, key, value)

        if self._progress_callback:
            self._progress_callback(self._progress)

    async def _process_with_limit(
        self,
        candidate: CandidateInput,
        candidate_id: str,
    ) -> tuple[str, dict | None, str | None]:
        """Process single candidate with concurrency limit."""
        async with self._semaphore:
            self._update_progress(
                current_candidate=candidate.full_name,
                current_step="Processing",
            )

            try:
                result = await self.process_func(candidate, candidate_id)
                self._update_progress(
                    completed=self._progress.completed + 1,
                    current_step="Complete",
                )
                return candidate_id, result, None

            except Exception as e:
                error_msg = f"{candidate.full_name}: {str(e)}"
                logger.error(f"Failed to process {candidate.full_name}: {e}")
                self._update_progress(
                    failed=self._progress.failed + 1,
                    errors=self._progress.errors + [error_msg],
                )
                return candidate_id, None, str(e)

    async def process_batch(
        self,
        candidates: list[CandidateInput],
    ) -> tuple[dict[str, dict], list[str]]:
        """Process all candidates in batch.

        Returns:
            Tuple of (results dict, errors list)
        """
        self._progress = BatchProgress(total=len(candidates))
        self._update_progress()

        # Pre-fetch employer data
        employers = [c.current_employer for c in candidates]
        logger.info(f"Pre-fetching data for {len(set(employers))} unique employers")
        self._update_progress(current_step="Fetching employer data")
        await self.employer_cache.batch_lookup_employers(employers)

        # Process candidates in parallel with rate limiting
        tasks = [
            self._process_with_limit(c, f"candidate_{i + 1}")
            for i, c in enumerate(candidates)
        ]

        results_raw = await asyncio.gather(*tasks, return_exceptions=True)

        # Collect results
        results = {}
        errors = []

        for item in results_raw:
            if isinstance(item, Exception):
                errors.append(str(item))
            else:
                candidate_id, result, error = item
                if result:
                    results[candidate_id] = result
                if error:
                    errors.append(error)

        logger.info(
            f"Batch complete: {len(results)} successful, {len(errors)} failed"
        )

        return results, errors

    def get_progress(self) -> BatchProgress:
        """Get current progress."""
        return self._progress

    def get_employer_cache_stats(self) -> dict:
        """Get employer cache statistics."""
        return self.employer_cache.get_stats()
