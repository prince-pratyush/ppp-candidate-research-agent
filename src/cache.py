"""Caching system with resume capability.

Caches intermediate results to allow resume on failure and avoid redundant API calls.
"""

import hashlib
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import Settings

logger = logging.getLogger(__name__)


class CacheManager:
    """Manages caching of enrichment and briefing results."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.cache_dir = settings.cache_dir
        self.ttl_hours = settings.cache_ttl_hours
        self.cache_dir.mkdir(exist_ok=True)
        self.index_file = self.cache_dir / "index.json"
        self._load_index()

    def _load_index(self) -> None:
        """Load cache index from disk."""
        if self.index_file.exists():
            try:
                with open(self.index_file) as f:
                    self.index = json.load(f)
            except (json.JSONDecodeError, IOError):
                self.index = {}
        else:
            self.index = {}

    def _save_index(self) -> None:
        """Save cache index to disk."""
        with open(self.index_file, "w") as f:
            json.dump(self.index, f, indent=2)

    def _generate_key(self, candidate_id: str, full_name: str, employer: str, title: str) -> str:
        """Generate cache key from candidate data."""
        data = f"{candidate_id}|{full_name}|{employer}|{title}"
        return hashlib.sha256(data.encode()).hexdigest()[:16]

    def _is_expired(self, timestamp: str) -> bool:
        """Check if cached entry is expired."""
        cached_time = datetime.fromisoformat(timestamp)
        expiry = cached_time + timedelta(hours=self.ttl_hours)
        return datetime.now() > expiry

    def get_enrichment(
        self,
        candidate_id: str,
        full_name: str,
        employer: str,
        title: str,
    ) -> dict | None:
        """Get cached enrichment data if valid."""
        key = self._generate_key(candidate_id, full_name, employer, title)

        if key not in self.index:
            return None

        entry = self.index[key]
        if self._is_expired(entry["timestamp"]):
            logger.info(f"Cache expired for {full_name}")
            return None

        cache_file = self.cache_dir / f"{key}_enrichment.json"
        if not cache_file.exists():
            return None

        try:
            with open(cache_file) as f:
                data = json.load(f)
                logger.info(f"Cache hit for enrichment: {full_name}")
                return data
        except (json.JSONDecodeError, IOError):
            return None

    def save_enrichment(
        self,
        candidate_id: str,
        full_name: str,
        employer: str,
        title: str,
        data: dict,
    ) -> None:
        """Save enrichment data to cache."""
        key = self._generate_key(candidate_id, full_name, employer, title)

        # Update index
        self.index[key] = {
            "candidate_id": candidate_id,
            "full_name": full_name,
            "timestamp": datetime.now().isoformat(),
            "type": "enrichment",
        }
        self._save_index()

        # Save data
        cache_file = self.cache_dir / f"{key}_enrichment.json"
        with open(cache_file, "w") as f:
            json.dump(data, f, indent=2)

        logger.info(f"Cached enrichment for {full_name}")

    def get_briefing(
        self,
        candidate_id: str,
        full_name: str,
        employer: str,
        title: str,
    ) -> dict | None:
        """Get cached briefing if valid."""
        key = self._generate_key(candidate_id, full_name, employer, title)

        if key not in self.index:
            return None

        entry = self.index[key]
        if self._is_expired(entry["timestamp"]):
            return None

        cache_file = self.cache_dir / f"{key}_briefing.json"
        if not cache_file.exists():
            return None

        try:
            with open(cache_file) as f:
                briefing_data = json.load(f)

            # Also load scoring/confidence if available
            conf_file = self.cache_dir / f"{key}_confidence.json"
            scoring_data = None
            confidence_data = None
            if conf_file.exists():
                with open(conf_file) as f:
                    extras = json.load(f)
                    scoring_data = extras.get("scoring")
                    confidence_data = extras.get("confidence")

            logger.info(f"Cache hit for briefing: {full_name}")
            # Always return wrapped format so process_csv can handle it uniformly
            return {
                "briefing": briefing_data,
                "scoring": scoring_data,
                "confidence": confidence_data,
                "enriched": None,
            }
        except (json.JSONDecodeError, IOError):
            return None

    def save_briefing(
        self,
        candidate_id: str,
        full_name: str,
        employer: str,
        title: str,
        briefing: dict,
        scoring: dict,
        confidence: dict,
    ) -> None:
        """Save briefing data to cache."""
        key = self._generate_key(candidate_id, full_name, employer, title)

        # Update index
        self.index[key] = {
            "candidate_id": candidate_id,
            "full_name": full_name,
            "timestamp": datetime.now().isoformat(),
            "type": "briefing",
        }
        self._save_index()

        # Save briefing
        cache_file = self.cache_dir / f"{key}_briefing.json"
        with open(cache_file, "w") as f:
            json.dump(briefing, f, indent=2)

        # Save confidence
        conf_file = self.cache_dir / f"{key}_confidence.json"
        with open(conf_file, "w") as f:
            json.dump({"scoring": scoring, "confidence": confidence}, f, indent=2)

        logger.info(f"Cached briefing for {full_name}")

    # ------------------------------------------------------------------ #
    # Search result cache — 30-day TTL, survives --no-cache              #
    # ------------------------------------------------------------------ #

    def get_search_results(
        self,
        candidate_id: str,
        full_name: str,
        employer: str,
        title: str,
    ) -> dict | None:
        """Get cached raw search results (30-day TTL, not cleared by --no-cache)."""
        key = self._generate_key(candidate_id, full_name, employer, title)
        cache_file = self.cache_dir / f"{key}_search.json"
        if not cache_file.exists():
            return None

        try:
            with open(cache_file) as f:
                data = json.load(f)
            # Check 30-day TTL
            cached_time = datetime.fromisoformat(data.get("_cached_at", "2000-01-01"))
            if datetime.now() > cached_time + timedelta(days=30):
                logger.info(f"Search cache expired (>30d) for {full_name}")
                return None
            logger.info(f"Search cache hit for {full_name}")
            return data.get("results")
        except (json.JSONDecodeError, IOError, ValueError):
            return None

    def save_search_results(
        self,
        candidate_id: str,
        full_name: str,
        employer: str,
        title: str,
        results: dict,
    ) -> None:
        """Save raw search results to cache (survives --no-cache)."""
        key = self._generate_key(candidate_id, full_name, employer, title)
        cache_file = self.cache_dir / f"{key}_search.json"
        with open(cache_file, "w") as f:
            json.dump({"_cached_at": datetime.now().isoformat(), "results": results}, f, indent=2)
        logger.info(f"Cached search results for {full_name}")

    def clear(self, include_search: bool = False) -> None:
        """Clear enrichment/briefing cache. Search cache preserved unless include_search=True."""
        import shutil
        if self.cache_dir.exists():
            if include_search:
                shutil.rmtree(self.cache_dir)
                self.cache_dir.mkdir()
                self.index = {}
                logger.info("Full cache cleared (including search results)")
            else:
                # Remove enrichment/briefing/confidence files, keep _search.json
                for f in self.cache_dir.iterdir():
                    if f.name != "index.json" and not f.name.endswith("_search.json"):
                        f.unlink()
                self.index = {}
                self._save_index()
                logger.info("Enrichment/briefing cache cleared (search results preserved)")

    def clear_candidate(
        self,
        candidate_id: str,
        full_name: str,
        employer: str,
        title: str,
    ) -> None:
        """Clear cache for a specific candidate."""
        key = self._generate_key(candidate_id, full_name, employer, title)

        if key in self.index:
            del self.index[key]
            self._save_index()

        # Remove files
        for suffix in ["_enrichment.json", "_briefing.json", "_confidence.json", "_search.json"]:
            cache_file = self.cache_dir / f"{key}{suffix}"
            if cache_file.exists():
                cache_file.unlink()

        logger.info(f"Cleared cache for {full_name}")

    def get_stats(self) -> dict:
        """Get cache statistics."""
        total = len(self.index)
        expired = sum(1 for entry in self.index.values() if self._is_expired(entry["timestamp"]))
        return {
            "total_entries": total,
            "valid_entries": total - expired,
            "expired_entries": expired,
            "cache_dir": str(self.cache_dir),
        }
