#!/usr/bin/env python3
"""CLI for PPP Candidate Research Agent.

Usage:
    python run.py candidates.csv
    python run.py candidates.csv --output results.json
    python run.py candidates.csv --no-cache
    python run.py --clear-cache
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from src.agent import CandidateResearchAgent
from src.config import Settings
from src.pdf_export import create_zip_archive, generate_all_pdfs

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser(
        description="PPP Candidate Research Agent - Transform candidate CSVs into recruiter briefings"
    )
    parser.add_argument(
        "csv_file",
        nargs="?",
        default="candidates.csv",
        help="Path to candidates CSV file (default: candidates.csv)",
    )
    parser.add_argument(
        "--output", "-o",
        default="output.json",
        help="Output JSON file path (default: output.json)",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Re-run Claude enrichment/structuring but reuse cached search results",
    )
    parser.add_argument(
        "--fresh-search",
        action="store_true",
        help="Re-run everything including live search queries (most expensive, most thorough)",
    )
    parser.add_argument(
        "--clear-cache",
        action="store_true",
        help="Clear enrichment/briefing cache and exit (search results preserved)",
    )
    parser.add_argument(
        "--clear-all-cache",
        action="store_true",
        help="Clear ALL cache including raw search results and exit",
    )
    parser.add_argument(
        "--generate-pdfs",
        action="store_true",
        help="Generate PDF briefings after processing",
    )
    parser.add_argument(
        "--pdfs-only",
        action="store_true",
        help="Regenerate PDFs from existing output.json without re-running pipeline",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable verbose logging",
    )

    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    # Load settings
    try:
        settings = Settings.from_env()
    except ValueError as e:
        logger.error(f"Configuration error: {e}")
        logger.info("Make sure .env file contains ANTHROPIC_API_KEY, EXA_API_KEY, and TAVILY_API_KEY")
        sys.exit(1)

    # Create agent
    agent = CandidateResearchAgent(settings)

    # Clear cache if requested
    if args.clear_cache:
        agent.clear_cache(include_search=False)
        logger.info("Enrichment/briefing cache cleared (search results preserved)")
        sys.exit(0)

    if args.clear_all_cache:
        agent.clear_cache(include_search=True)
        logger.info("Full cache cleared including search results")
        sys.exit(0)

    if args.pdfs_only:
        import json as _json
        from src.schemas import (
            CandidateConfidence,
            FieldConfidence,
            OutputFile,
            RoleFitBreakdown,
        )

        output_path = Path(args.output)
        if not output_path.exists():
            logger.error(f"output.json not found at {output_path}")
            sys.exit(1)

        output = OutputFile.model_validate_json(output_path.read_text())

        _log_path = output_path.parent / "research_log.json"
        _log_by_name: dict = {}
        if _log_path.exists():
            _raw_log = _json.loads(_log_path.read_text())
            for _c in _raw_log.get("candidates", []):
                _log_by_name[_c["full_name"]] = _c

        confidences, scorings = [], []
        for briefing in output.candidates:
            _entry = _log_by_name.get(briefing.full_name, {})
            v_score = _entry.get("verification", {}).get("score", 0.4) if _entry else 0.4
            confidences.append(CandidateConfidence(
                overall=round(min(0.9, v_score * 0.4 + 0.35), 2),
                career_narrative=FieldConfidence(score=round(v_score * 0.5 + 0.25, 2), basis="inferred"),
                tenure_years=FieldConfidence(score=0.5, basis="estimated"),
                firm_aum_context=FieldConfidence(score=0.8, basis="inferred"),
                mobility_signal=FieldConfidence(score=0.6, basis="estimated"),
                role_fit=FieldConfidence(score=round(v_score * 0.4 + 0.35, 2), basis="inferred"),
            ))
            scoring_data = _entry.get("scoring_breakdown") if _entry else None
            scoring = None
            if scoring_data:
                try:
                    scoring = RoleFitBreakdown.model_validate(scoring_data)
                except Exception:
                    pass
            scorings.append(scoring)

        pdf_paths = generate_all_pdfs(output.candidates, confidences, scorings, settings.pdf_dir)
        zip_path = create_zip_archive(pdf_paths, settings.output_dir)
        logger.info(f"PDFs regenerated: {len(pdf_paths)} files → {settings.pdf_dir}")
        logger.info(f"ZIP archive: {zip_path}")
        sys.exit(0)

    # Check input file
    csv_path = Path(args.csv_file)
    if not csv_path.exists():
        logger.error(f"CSV file not found: {csv_path}")
        sys.exit(1)

    # Progress callback for CLI
    def progress_callback(progress):
        pct = progress.percentage
        candidate = progress.current_candidate or "Starting"
        step = progress.current_step or ""
        print(f"\r[{pct:5.1f}%] {progress.completed}/{progress.total} - {candidate} {step}", end="", flush=True)

    # Run the agent
    logger.info(f"Processing candidates from {csv_path}")
    logger.info(f"Output will be saved to {args.output}")

    try:
        output, research_log = asyncio.run(
            agent.process_csv(
                csv_path,
                args.output,
                use_cache=not (args.no_cache or args.fresh_search),
                use_search_cache=not args.fresh_search,
                progress_callback=progress_callback,
            )
        )
        print()  # New line after progress
    except Exception as e:
        logger.error(f"Processing failed: {e}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)

    # Summary
    logger.info(f"Successfully processed {len(output.candidates)} candidates")
    logger.info(f"Output saved to: {args.output}")
    logger.info(f"Research log saved to: research_log.json")

    # Print summary
    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)

    for briefing in output.candidates:
        mobility_bar = "█" * briefing.mobility_signal.score + "░" * (5 - briefing.mobility_signal.score)
        fit_bar = "█" * briefing.role_fit.score + "░" * (10 - briefing.role_fit.score)

        print(f"\n{briefing.full_name}")
        print(f"  {briefing.current_role.title} @ {briefing.current_role.employer}")
        print(f"  Mobility: {mobility_bar} ({briefing.mobility_signal.score}/5)")
        print(f"  Role Fit: {fit_bar} ({briefing.role_fit.score}/10)")

    print("\n" + "=" * 60)

    # Generate PDFs if requested
    if args.generate_pdfs:
        logger.info("Generating PDF briefings...")

        import json as _json
        from src.schemas import CandidateConfidence, FieldConfidence, RoleFitBreakdown

        # Load scoring/confidence from research_log.json (works for both live and cached runs)
        _log_path = Path(args.output).parent / "research_log.json"
        _log_by_name = {}
        if _log_path.exists():
            with open(_log_path) as _f:
                _raw_log = _json.load(_f)
            for _c in _raw_log.get("candidates", []):
                _log_by_name[_c["full_name"]] = _c

        confidences = []
        scorings = []
        for briefing in output.candidates:
            _entry = _log_by_name.get(briefing.full_name, {})

            # Build confidence from verification score
            v_score = _entry.get("verification", {}).get("score", 0.4) if _entry else 0.4
            conf = CandidateConfidence(
                overall=round(min(0.9, v_score * 0.4 + 0.35), 2),
                career_narrative=FieldConfidence(score=round(v_score * 0.5 + 0.25, 2), basis="inferred"),
                tenure_years=FieldConfidence(score=0.5, basis="estimated"),
                firm_aum_context=FieldConfidence(score=0.8, basis="inferred"),
                mobility_signal=FieldConfidence(score=0.6, basis="estimated"),
                role_fit=FieldConfidence(score=round(v_score * 0.4 + 0.35, 2), basis="inferred"),
            )
            confidences.append(conf)

            # Build scoring breakdown from log
            scoring = None
            scoring_data = _entry.get("scoring_breakdown") if _entry else None
            if scoring_data:
                try:
                    scoring = RoleFitBreakdown.model_validate(scoring_data)
                except Exception:
                    pass
            scorings.append(scoring)

        pdf_paths = generate_all_pdfs(
            output.candidates,
            confidences,
            scorings,
            settings.pdf_dir,
        )

        zip_path = create_zip_archive(pdf_paths, settings.output_dir)
        logger.info(f"PDFs generated: {len(pdf_paths)} files")
        logger.info(f"ZIP archive: {zip_path}")

    # Validate output
    print("\n" + "=" * 60)
    print("VALIDATION")
    print("=" * 60)

    from src.schemas import OutputFile
    try:
        with open(args.output) as f:
            OutputFile.model_validate_json(f.read())
        print("✅ output.json validates against Section 4 schema")
    except Exception as e:
        print(f"❌ Validation error: {e}")

    print("\nDone!")


if __name__ == "__main__":
    main()
