"""PDF export for candidate briefings.

Generates professional one-page briefings using ReportLab.
"""

import logging
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .config import Settings
from .schemas import CandidateBriefing, CandidateConfidence, RoleFitBreakdown

logger = logging.getLogger(__name__)


def _safe(text: str) -> str:
    """Escape characters that ReportLab Paragraph interprets as XML/math markup.

    ReportLab treats $...$ as math mode (like LaTeX) and bare & / < / > as XML.
    Replace these before passing any user-supplied string to Paragraph().
    """
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    # Dollar signs: use the HTML numeric entity so ReportLab treats them literally
    text = text.replace("$", "&#36;")
    return text


# Color palette
PPP_BLUE = colors.HexColor("#1a365d")
PPP_LIGHT_BLUE = colors.HexColor("#e2e8f0")
SCORE_GREEN = colors.HexColor("#38a169")
SCORE_YELLOW = colors.HexColor("#d69e2e")
SCORE_RED = colors.HexColor("#e53e3e")


def _get_score_color(score: float, max_score: float) -> colors.Color:
    """Get color based on score percentage."""
    pct = score / max_score
    if pct >= 0.7:
        return SCORE_GREEN
    elif pct >= 0.5:
        return SCORE_YELLOW
    return SCORE_RED


def _score_hex(score: float, max_score: float) -> str:
    """Return a hex color string for use inside ReportLab XML font tags."""
    pct = score / max_score
    if pct >= 0.7:
        return "#38a169"
    elif pct >= 0.5:
        return "#d69e2e"
    return "#e53e3e"


def _recommendation(fit_score: int, mobility_score: int) -> tuple[str, str]:
    """Return (label, background_hex) for the recommendation badge."""
    if fit_score >= 8:
        return "PRIORITY CALL", "#1a365d"   # PPP blue — strong fit
    elif fit_score >= 6:
        if mobility_score >= 4:
            return "CALL NOW", "#38a169"    # Green — good fit + likely to move
        return "CONSIDER", "#2b6cb0"        # Mid-blue — good fit, timing uncertain
    elif fit_score >= 4:
        return "ASSESS FIRST", "#d69e2e"    # Amber — partial fit
    return "HOLD", "#718096"                # Grey — weak fit


def _format_tenure(tenure_years: float | None) -> str:
    """Format tenure for display. Marks unverified defaults explicitly."""
    if tenure_years is None:
        return "tenure: unverified from public sources"
    if tenure_years == 3.0:
        return "~3.0 yrs in role (est.)"
    return f"{tenure_years:.1f} yrs in role"


def _create_score_bar(score: int, max_score: int) -> str:
    """Create score bar with exactly max_score segments, score of them filled.

    Mobility (1-5): 5 segments total e.g. ■■■■□
    Role fit (1-10): 10 segments total e.g. ■■■■■■■■□□
    """
    filled = max(0, min(score, max_score))
    return "■" * filled + "□" * (max_score - filled)


def generate_candidate_pdf(
    briefing: CandidateBriefing,
    confidence: CandidateConfidence,
    scoring: RoleFitBreakdown | None,
    output_dir: Path,
) -> Path:
    """Generate PDF briefing for a single candidate."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Create safe filename
    safe_name = briefing.full_name.replace(" ", "_").replace("/", "_")
    pdf_path = output_dir / f"{safe_name}_briefing.pdf"

    # Create document
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        rightMargin=15 * mm,
        leftMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
    )

    # Styles
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "Title",
        parent=styles["Heading1"],
        fontSize=20,
        textColor=PPP_BLUE,
        spaceAfter=2 * mm,
    )

    subtitle_style = ParagraphStyle(
        "Subtitle",
        parent=styles["Normal"],
        fontSize=11,
        textColor=colors.gray,
        spaceAfter=5 * mm,
    )

    section_style = ParagraphStyle(
        "Section",
        parent=styles["Heading2"],
        fontSize=12,
        textColor=PPP_BLUE,
        spaceBefore=4 * mm,
        spaceAfter=2 * mm,
    )

    body_style = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontSize=10,
        leading=14,
        spaceAfter=3 * mm,
    )

    small_style = ParagraphStyle(
        "Small",
        parent=styles["Normal"],
        fontSize=8,
        textColor=colors.gray,
    )

    # Build content
    story = []

    # Header
    story.append(Paragraph("CANDIDATE BRIEFING", title_style))
    story.append(
        Paragraph(
            f"{briefing.full_name}",
            ParagraphStyle(
                "Name",
                parent=title_style,
                fontSize=16,
                textColor=colors.black,
            ),
        )
    )
    story.append(
        Paragraph(
            _safe(
                f"{briefing.current_role.title} | {briefing.current_role.employer} | "
                + _format_tenure(briefing.current_role.tenure_years)
            ),
            subtitle_style,
        )
    )

    story.append(Spacer(1, 3 * mm))

    # Career Narrative
    story.append(Paragraph("CAREER NARRATIVE", section_style))
    story.append(Paragraph(_safe(briefing.career_narrative), body_style))

    # Two-column section: Experience Tags + Firm Context
    story.append(Spacer(1, 2 * mm))

    # Experience Tags
    tags_text = " | ".join(briefing.experience_tags[:6])
    story.append(Paragraph("EXPERIENCE", section_style))
    story.append(Paragraph(_safe(tags_text), body_style))

    # Firm Context
    story.append(Paragraph("FIRM CONTEXT", section_style))
    story.append(Paragraph(_safe(briefing.firm_aum_context), body_style))

    # Scores Section — numbers only, no bars
    story.append(Spacer(1, 3 * mm))

    mob_score = briefing.mobility_signal.score
    fit_score = briefing.role_fit.score

    scores_data = [
        [
            Paragraph("<b>MOBILITY SIGNAL</b>", body_style),
            Paragraph("<b>ROLE FIT</b>", body_style),
        ],
        [
            Paragraph(
                f'<font color="{_score_hex(mob_score, 5)}">'
                f'<b>{mob_score}/5</b></font>',
                body_style,
            ),
            Paragraph(
                f'<font color="{_score_hex(fit_score, 10)}">'
                f'<b>{fit_score}/10</b></font>',
                body_style,
            ),
        ],
        [
            Paragraph(_safe(briefing.mobility_signal.rationale[:400]), small_style),
            Paragraph(_safe(briefing.role_fit.justification[:400]), small_style),
        ],
    ]

    scores_table = Table(scores_data, colWidths=[90 * mm, 90 * mm])
    scores_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2 * mm),
            ]
        )
    )
    story.append(scores_table)

    # Scoring Breakdown (if available)
    if scoring and scoring.criteria_scores:
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph("SCORING BREAKDOWN", section_style))

        # Distinct colours: EXCEEDED=PPP blue, FULLY_MET=green, PARTIAL=orange, NOT_MET=red
        result_colors = {
            "EXCEEDED": "#1a365d",
            "FULLY_MET": "#38a169",
            "PARTIAL": "#d69e2e",
            "NOT_MET": "#e53e3e",
        }

        breakdown_data = [["Criterion", "Result", "Evidence"]]
        for cs in scoring.criteria_scores[:6]:
            rc = result_colors.get(cs.result, "#555555")
            evidence_text = cs.evidence[:80] + "..." if len(cs.evidence) > 80 else cs.evidence
            breakdown_data.append(
                [
                    cs.criterion.replace("_", " ").title(),
                    f'<font color="{rc}"><b>{cs.result}</b></font>',
                    _safe(evidence_text),
                ]
            )

        breakdown_table = Table(
            [[Paragraph(str(cell), small_style) for cell in row] for row in breakdown_data],
            colWidths=[40 * mm, 28 * mm, 112 * mm],
        )
        breakdown_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), PPP_LIGHT_BLUE),
                    ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5 * mm),
                    ("TOPPADDING", (0, 0), (-1, -1), 1.5 * mm),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.lightgrey),
                ]
            )
        )
        story.append(breakdown_table)

    # Recommendation badge — one clear action word after scoring
    story.append(Spacer(1, 3 * mm))
    rec_label, rec_hex = _recommendation(briefing.role_fit.score, briefing.mobility_signal.score)
    rec_style = ParagraphStyle(
        "Rec",
        parent=body_style,
        backColor=colors.HexColor(rec_hex),
        textColor=colors.white,
        borderPadding=(2 * mm, 4 * mm, 2 * mm, 4 * mm),
        fontSize=11,
        leading=16,
    )
    story.append(Paragraph(f"<b>RECOMMENDATION: {rec_label}</b>", rec_style))

    # Outreach Hook
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("OUTREACH HOOK", section_style))

    hook_style = ParagraphStyle(
        "Hook",
        parent=body_style,
        backColor=PPP_LIGHT_BLUE,
        borderPadding=3 * mm,
        leftIndent=2 * mm,
        rightIndent=2 * mm,
    )
    story.append(Paragraph(f'&#8220;{_safe(briefing.outreach_hook)}&#8221;', hook_style))

    # Footer
    story.append(Spacer(1, 5 * mm))

    footer_text = (
        f"Platinum Pacific Partners | Generated: "
        f"{__import__('datetime').datetime.now().strftime('%Y-%m-%d')}"
    )
    story.append(Paragraph(footer_text, small_style))

    # Build PDF
    doc.build(story)
    logger.info(f"Generated PDF: {pdf_path}")

    return pdf_path


def generate_all_pdfs(
    briefings: list[CandidateBriefing],
    confidences: list[CandidateConfidence],
    scorings: list[RoleFitBreakdown | None],
    output_dir: Path,
) -> list[Path]:
    """Generate PDFs for all candidates."""
    paths = []
    for briefing, confidence, scoring in zip(briefings, confidences, scorings):
        try:
            path = generate_candidate_pdf(briefing, confidence, scoring, output_dir)
            paths.append(path)
        except Exception as e:
            logger.error(f"Failed to generate PDF for {briefing.full_name}: {e}")

    logger.info(f"Generated {len(paths)} PDFs in {output_dir}")
    return paths


def create_zip_archive(pdf_paths: list[Path], output_path: Path) -> Path:
    """Create ZIP archive of all PDFs."""
    import zipfile

    zip_path = output_path / "briefings.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for pdf_path in pdf_paths:
            zf.write(pdf_path, pdf_path.name)

    logger.info(f"Created ZIP archive: {zip_path}")
    return zip_path
