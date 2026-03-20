"""Configuration and environment settings."""

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(override=True)


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment."""

    anthropic_api_key: str
    exa_api_key: str
    tavily_api_key: str

    # Paths
    cache_dir: Path = Path(".cache")
    output_dir: Path = Path("output")
    pdf_dir: Path = Path("output/pdfs")

    # Rate limiting
    max_concurrent_candidates: int = 3
    search_timeout_seconds: int = 30

    # Claude model
    model: str = "claude-sonnet-4-20250514"
    max_tokens: int = 4096

    # Exa settings
    exa_results_per_query: int = 8

    # Tavily settings
    tavily_results_per_query: int = 5

    # Cache TTL
    cache_ttl_hours: int = 24

    @classmethod
    def from_env(cls) -> "Settings":
        """Load settings from environment variables."""
        anthropic_key = os.getenv("ANTHROPIC_API_KEY")
        exa_key = os.getenv("EXA_API_KEY")
        tavily_key = os.getenv("TAVILY_API_KEY")

        if not anthropic_key:
            raise ValueError("ANTHROPIC_API_KEY environment variable is required")
        if not exa_key:
            raise ValueError("EXA_API_KEY environment variable is required")
        if not tavily_key:
            raise ValueError("TAVILY_API_KEY environment variable is required")

        return cls(
            anthropic_api_key=anthropic_key,
            exa_api_key=exa_key,
            tavily_api_key=tavily_key,
        )

    def ensure_dirs(self) -> None:
        """Create required directories if they don't exist."""
        self.cache_dir.mkdir(exist_ok=True)
        self.output_dir.mkdir(exist_ok=True)
        self.pdf_dir.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    """Get application settings singleton."""
    return Settings.from_env()
