"""Streamlit UI for PPP Candidate Research Agent."""

import asyncio
import json
import logging
from pathlib import Path

import pandas as pd
import streamlit as st

from src.agent import CandidateResearchAgent
from src.config import Settings
from src.pdf_export import create_zip_archive, generate_all_pdfs
from src.schemas import CandidateBriefing, CandidateConfidence, RoleFitBreakdown

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

st.set_page_config(
    page_title="PPP Candidate Research Agent",
    page_icon="🎯",
    layout="wide",
)


def get_confidence_color(score: float) -> str:
    """Get color for confidence display."""
    if score >= 0.7:
        return "green"
    elif score >= 0.5:
        return "orange"
    return "red"


def display_candidate_card(
    briefing: CandidateBriefing,
    confidence: CandidateConfidence,
    scoring: RoleFitBreakdown | None,
    expanded: bool = False,
):
    """Display a candidate briefing card."""
    conf_color = get_confidence_color(confidence.overall)

    with st.expander(
        f"**{briefing.full_name}** — {briefing.current_role.title} @ "
        f"{briefing.current_role.employer} — Fit: {briefing.role_fit.score}/10",
        expanded=expanded,
    ):
        # Header row
        cols = st.columns([2, 1, 1, 1])
        with cols[0]:
            st.markdown(f"**{briefing.current_role.tenure_years:.1f} years** in role")
        with cols[1]:
            st.markdown(f"Mobility: **{briefing.mobility_signal.score}/5**")
        with cols[2]:
            st.markdown(f"Role Fit: **{briefing.role_fit.score}/10**")
        with cols[3]:
            st.markdown(
                f"Confidence: :{conf_color}[**{confidence.overall:.0%}**]"
            )

        st.divider()

        # Career Narrative
        st.markdown("##### Career Narrative")
        st.write(briefing.career_narrative)

        # Two columns
        col1, col2 = st.columns(2)

        with col1:
            st.markdown("##### Experience Tags")
            tags_html = " ".join(
                f'<span style="background-color: #e2e8f0; padding: 2px 8px; '
                f'border-radius: 4px; margin: 2px; display: inline-block;">{tag}</span>'
                for tag in briefing.experience_tags
            )
            st.markdown(tags_html, unsafe_allow_html=True)

            st.markdown("##### Mobility Signal")
            st.progress(briefing.mobility_signal.score / 5)
            st.caption(briefing.mobility_signal.rationale)

        with col2:
            st.markdown("##### Firm Context")
            st.write(briefing.firm_aum_context)

            st.markdown("##### Role Fit")
            st.progress(briefing.role_fit.score / 10)
            st.caption(briefing.role_fit.justification)

        # Scoring Breakdown
        if scoring:
            st.markdown("##### Scoring Breakdown")
            breakdown_data = []
            for cs in scoring.criteria_scores:
                result_emoji = (
                    "✅" if cs.result in ("EXCEEDED", "FULLY_MET")
                    else "⚠️" if cs.result == "PARTIAL"
                    else "❌"
                )
                breakdown_data.append({
                    "Criterion": cs.criterion.replace("_", " ").title(),
                    "Result": f"{result_emoji} {cs.result}",
                    "Points": f"{cs.points:.1f}/{cs.max_points:.1f}",
                    "Evidence": cs.evidence[:80] + "..." if len(cs.evidence) > 80 else cs.evidence,
                })
            st.dataframe(pd.DataFrame(breakdown_data), hide_index=True)

        # Outreach Hook
        st.markdown("##### Outreach Hook")
        st.info(f'"{briefing.outreach_hook}"')


def main():
    st.title("🎯 PPP Candidate Research Agent")
    st.markdown(
        "Transform candidate CSVs into structured recruiter briefings for "
        "Platinum Pacific Partners."
    )

    # Sidebar
    with st.sidebar:
        st.header("Settings")

        use_cache = st.checkbox("Use cache", value=True)
        if st.button("Clear Cache"):
            try:
                settings = Settings.from_env()
                agent = CandidateResearchAgent(settings)
                agent.clear_cache()
                st.success("Cache cleared!")
            except Exception as e:
                st.error(f"Error: {e}")

        st.divider()
        st.markdown("### About")
        st.markdown(
            "This agent uses:\n"
            "- **Exa** for people search\n"
            "- **Tavily** for company/news search\n"
            "- **Claude** for synthesis\n\n"
            "Produces verified, scored briefings."
        )

    # Main content
    tab1, tab2, tab3 = st.tabs(["📤 Upload", "📊 Results", "📋 Research Log"])

    with tab1:
        st.header("Upload Candidates")

        uploaded_file = st.file_uploader(
            "Upload candidates.csv",
            type=["csv"],
            help="CSV with columns: full_name, current_employer, current_title, linkedin_url",
        )

        if uploaded_file:
            df = pd.read_csv(uploaded_file)
            st.markdown("### Preview")
            st.dataframe(df)

            if st.button("🚀 Generate Briefings", type="primary"):
                try:
                    settings = Settings.from_env()
                except ValueError as e:
                    st.error(f"Configuration error: {e}")
                    st.info("Make sure .env file contains ANTHROPIC_API_KEY, EXA_API_KEY, and TAVILY_API_KEY")
                    return

                # Save uploaded file temporarily
                temp_path = Path("temp_candidates.csv")
                df.to_csv(temp_path, index=False)

                # Progress tracking
                progress_bar = st.progress(0)
                status_text = st.empty()

                def progress_callback(progress):
                    pct = progress.percentage / 100
                    progress_bar.progress(pct)
                    status_text.text(
                        f"Processing {progress.completed}/{progress.total}: "
                        f"{progress.current_candidate or 'Starting...'}"
                    )

                # Run agent
                agent = CandidateResearchAgent(settings)

                with st.spinner("Processing candidates..."):
                    output, research_log = asyncio.run(
                        agent.process_csv(
                            temp_path,
                            "output.json",
                            use_cache=use_cache,
                            progress_callback=progress_callback,
                        )
                    )

                # Clean up
                temp_path.unlink()

                progress_bar.progress(1.0)
                status_text.text(f"Complete! Processed {len(output.candidates)} candidates.")

                st.success(f"Generated briefings for {len(output.candidates)} candidates!")
                st.session_state["output"] = output
                st.session_state["research_log"] = research_log

                # Load full results for display
                with open("output.json") as f:
                    st.session_state["results"] = json.load(f)

    with tab2:
        st.header("Results")

        if "output" not in st.session_state:
            st.info("Upload and process candidates first.")
            return

        output = st.session_state["output"]

        # Summary metrics
        cols = st.columns(4)
        with cols[0]:
            st.metric("Candidates", len(output.candidates))
        with cols[1]:
            avg_fit = sum(c.role_fit.score for c in output.candidates) / len(output.candidates)
            st.metric("Avg Role Fit", f"{avg_fit:.1f}/10")
        with cols[2]:
            high_mobility = sum(1 for c in output.candidates if c.mobility_signal.score >= 4)
            st.metric("High Mobility", high_mobility)
        with cols[3]:
            high_fit = sum(1 for c in output.candidates if c.role_fit.score >= 7)
            st.metric("High Fit (7+)", high_fit)

        st.divider()

        # Load confidence and scoring data
        try:
            with open("research_log.json") as f:
                log_data = json.load(f)
        except FileNotFoundError:
            log_data = {"candidates": []}

        # Display each candidate
        for i, briefing in enumerate(output.candidates):
            # Find matching log entry
            log_entry = next(
                (c for c in log_data.get("candidates", []) if c["candidate_id"] == briefing.candidate_id),
                None,
            )

            # Build confidence object
            conf_data = {
                "overall": 0.7,
                "career_narrative": {"score": 0.7, "basis": "inferred", "sources": []},
                "tenure_years": {"score": 0.6, "basis": "estimated", "sources": []},
                "firm_aum_context": {"score": 0.7, "basis": "inferred", "sources": []},
                "mobility_signal": {"score": 0.6, "basis": "estimated", "sources": []},
                "role_fit": {"score": 0.7, "basis": "inferred", "sources": []},
            }
            confidence = CandidateConfidence.model_validate(conf_data)

            # Build scoring object
            scoring = None
            if log_entry and log_entry.get("scoring_breakdown"):
                scoring = RoleFitBreakdown.model_validate(log_entry["scoring_breakdown"])

            display_candidate_card(briefing, confidence, scoring, expanded=(i == 0))

        st.divider()

        # Downloads
        st.header("Downloads")
        col1, col2, col3 = st.columns(3)

        with col1:
            with open("output.json") as f:
                st.download_button(
                    "📥 Download JSON",
                    f.read(),
                    "output.json",
                    "application/json",
                )

        with col2:
            # Generate PDFs
            if st.button("📄 Generate PDFs"):
                settings = Settings.from_env()
                pdf_paths = generate_all_pdfs(
                    output.candidates,
                    [confidence] * len(output.candidates),  # Simplified
                    [None] * len(output.candidates),
                    settings.pdf_dir,
                )
                zip_path = create_zip_archive(pdf_paths, settings.output_dir)
                with open(zip_path, "rb") as f:
                    st.download_button(
                        "📥 Download PDFs (ZIP)",
                        f.read(),
                        "briefings.zip",
                        "application/zip",
                    )

        with col3:
            if Path("research_log.json").exists():
                with open("research_log.json") as f:
                    st.download_button(
                        "📥 Download Research Log",
                        f.read(),
                        "research_log.json",
                        "application/json",
                    )

    with tab3:
        st.header("Research Log")

        if "research_log" not in st.session_state:
            st.info("Process candidates to see the research log.")
            return

        log = st.session_state["research_log"]

        st.markdown(f"**Run ID:** {log.run_id}")
        st.markdown(f"**Started:** {log.started_at}")
        st.markdown(f"**Completed:** {log.completed_at}")
        st.markdown(f"**Total Candidates:** {log.total_candidates}")

        st.divider()

        for entry in log.candidates:
            with st.expander(f"{entry.full_name} — {entry.verification.status}"):
                st.markdown("##### Searches Performed")
                for search in entry.searches_performed:
                    st.markdown(f"- **{search['type']}** ({search['source']}): `{search['query'][:60]}...`")

                st.markdown("##### Verification")
                st.markdown(f"Status: **{entry.verification.status}** (score: {entry.verification.score:.2f})")

                if entry.verification.evidence:
                    st.markdown("Evidence:")
                    for ev in entry.verification.evidence[:3]:
                        st.caption(f'"{ev.relationship_phrase}" — {ev.source_url[:50]}...')

                if entry.verification.disambiguation_notes:
                    st.warning(entry.verification.disambiguation_notes)

                st.caption(f"Processing time: {entry.processing_time_seconds:.1f}s")


if __name__ == "__main__":
    main()
