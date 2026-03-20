# PPP Candidate Research Agent

A Claude-powered research pipeline that transforms a CSV of candidate names into structured recruiter briefings for **Platinum Pacific Partners (PPP)**, a specialist executive search firm focused on the Australian funds management industry.

The agent automates the candidate research workflow — turning a name and employer into a fully sourced, schema-validated briefing that tells a consultant whether a candidate is worth calling, what their career story is, how mobile they might be, and how they fit the role being hired for.

---

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure API keys
cp .env.example .env
# Edit .env — requires ANTHROPIC_API_KEY, EXA_API_KEY, TAVILY_API_KEY

# 3. Run
python run.py candidates.csv --generate-pdfs
```

Output: `output.json` (schema-validated), `research_log.json` (audit trail), `output/pdfs/` (one PDF per candidate), `output/briefings.zip`.

---

## How It Works

The pipeline runs three stages per candidate — **search → enrich → structure** — each independently cacheable, with deterministic fallbacks beneath every LLM call.

```
CSV Input
    │
    ▼
┌───────────────────────────────────────────────────┐
│  STAGE 1 — SEARCH + VERIFICATION                  │
│                                                   │
│  6 parallel searches per candidate:               │
│    Exa [1] current role anchor                    │
│    Exa [2] broad career history sweep             │
│    Exa [3] tier-1 employer sweep                  │
│             (BlackRock / JPMorgan / UBS / ...)    │
│    Exa [4] candidate news (appointments/events)   │
│    Tavily [5] employer AUM + financials           │
│    Tavily [6] employer news (M&A, restructures)   │
│                                                   │
│  → Merge + URL-deduplicate career results         │
│  → Verify candidate identity (regex entity        │
│    extraction + fuzzy name matching)              │
└───────────────────────────────────────────────────┘
    │
    ▼
┌───────────────────────────────────────────────────┐
│  STAGE 2 — ENRICHMENT (Claude call #1)            │
│                                                   │
│  Claude synthesises search results into:          │
│    career_facts, current_role_details,            │
│    employer_context, timing_signals               │
│                                                   │
│  → Deterministic fallback: if career_facts empty, │
│    inject matching raw snippets directly          │
│    (Claude cannot silently discard found data)    │
└───────────────────────────────────────────────────┘
    │
    ▼
┌───────────────────────────────────────────────────┐
│  STAGE 3 — SCORING + STRUCTURING (Claude call #2) │
│                                                   │
│  Deterministic role-fit score across 6 criteria:  │
│    - Years of experience                          │
│    - Institutional track record                   │
│    - Network reach                                │
│    - Team leadership                              │
│    - Product knowledge                            │
│    - Australian market profile                    │
│                                                   │
│  Score passed to Claude as context — validated    │
│  and justified, not invented                      │
│                                                   │
│  Claude generates final JSON briefing:            │
│    career_narrative, firm_aum_context,            │
│    mobility_signal, role_fit, outreach_hook       │
│                                                   │
│  Pydantic validates against output schema         │
└───────────────────────────────────────────────────┘
    │
    ▼
output.json + research_log.json + PDFs
```

### Why Three Career Search Queries

Exa's neural search is non-deterministic — the same query returns different results across runs. Running one query risks silently missing a candidate's prior career history (e.g. a BlackRock background surfaces on one run but not the next). Three parallel formulations — role-anchored, history-focused, and employer-sweep — mean any single query failure is covered by the others.

### Why the Deterministic Career Fallback

Claude's enrichment step sometimes over-hedges: it sees "Andrew Swan (PM at BlackRock)" and "Andrew Swan (distribution at Pendal)" and decides these may be different people, returning empty `career_facts`. The fallback scans raw search snippets programmatically after enrichment. If a snippet mentions the candidate's surname alongside a known tier-1 employer or career-signal term, it is injected directly into `career_facts` with an uncertainty label. Claude's judgment cannot silently discard data the search actually found.

### Why Deterministic Scoring Before Claude

Asking Claude to score role fit freeform produces convergence to 6–7 for every candidate regardless of actual fit — the path-of-least-resistance middle. Instead, six weighted criteria are evaluated deterministically over enriched text, producing EXCEEDED / FULLY_MET / PARTIAL / NOT_MET with exact evidence strings. The pre-computed breakdown is passed to Claude as context. Claude validates and justifies the score; it does not invent one.

### Why Hybrid Search (Exa + Tavily)

Exa's neural search indexes professional bios and LinkedIn profiles — optimised for people-centric queries. Tavily is optimised for factual web and news retrieval — AUM figures, acquisition announcements, fund flow data. Using both covers the full information need without compromise.

---

## CLI Reference

```bash
# Standard run (uses cache if available)
python run.py candidates.csv

# Custom output path
python run.py candidates.csv --output results.json

# Generate PDFs after pipeline completes
python run.py candidates.csv --generate-pdfs

# Regenerate PDFs from existing output.json — no pipeline re-run
python run.py --pdfs-only

# Re-run Claude synthesis using cached search results
# (use after changing prompts — no search API cost)
python run.py candidates.csv --no-cache

# Full fresh run — new searches and new synthesis
python run.py candidates.csv --fresh-search

# Clear enrichment/briefing cache (search results preserved)
python run.py --clear-cache

# Clear everything including search results
python run.py --clear-all-cache

# Verbose logging
python run.py candidates.csv --verbose
```

### Cache Behaviour

| Command | Search API calls | Claude API calls |
|---|---|---|
| No flags (cache hit) | 0 | 0 |
| `--no-cache` | 0 (reuses cached search results) | Yes — re-synthesises |
| `--fresh-search` | Yes — full 6-query fan-out | Yes — re-synthesises |

Raw search results are cached for 30 days. Enrichment and briefing results use a 24-hour TTL. This separation means prompt iterations never burn search API quota.

---

## Streamlit UI

```bash
streamlit run app.py
```

Three tabs:

- **Upload** — CSV preview, "Generate Briefings" button, real-time progress bar
- **Results** — per-candidate cards with all briefing fields, scoring breakdown, download buttons (JSON / PDF ZIP / research log)
- **Research Log** — per-candidate audit view showing all search queries, verification evidence, and processing time

---

## Input Format

CSV with columns:

| Column | Required | Description |
|---|---|---|
| `full_name` | Yes | Candidate's full name |
| `current_employer` | Yes | Current company |
| `current_title` | Yes | Current job title |
| `linkedin_url` | No | LinkedIn profile URL |

```csv
full_name,current_employer,current_title,linkedin_url
Andrew Swan,Pendal Group,Head of Distribution,
Nikki Thomas,Magellan Financial Group,Senior Business Development Manager,
```

---

## Output Format

### output.json

Validates against the Pydantic output schema. Each candidate record:

```json
{
  "candidate_id": "candidate_1",
  "full_name": "Andrew Swan",
  "current_role": {
    "title": "Head of Distribution",
    "employer": "Pendal Group",
    "tenure_years": 4.0
  },
  "career_narrative": "Search results suggest Swan spent approximately 9 years at BlackRock across Asian equities before moving into distribution, with prior roles at JP Morgan Asset Management. His path from portfolio management to Head of Distribution at Pendal (since 2022) is atypical and indicative of strong commercial instincts. Pendal's ongoing integration with Perpetual adds urgency to any outreach.",
  "experience_tags": ["wholesale", "institutional", "distribution", "asset_management", "multi_asset"],
  "firm_aum_context": "Pendal Group manages AU$111B globally through multiple subsidiaries, with Pendal Asset Management at $42.5B AUM. Currently being acquired by Perpetual Limited.",
  "mobility_signal": {
    "score": 4,
    "rationale": "Major acquisition in progress with Perpetual, recent $2.5B outflows, and ongoing integration creates uncertainty around role security and team structure."
  },
  "role_fit": {
    "role": "Head of Distribution / National BDM",
    "score": 8,
    "justification": "Current title is Head of Distribution at established mid-tier manager. Applying 8-10 anchor: exact title match at appropriate scale firm, investment-to-distribution arc is a differentiator."
  },
  "outreach_hook": "With Pendal's integration into Perpetual proceeding and recent outflow pressures, worth discussing how the combined distribution strategy is evolving."
}
```

**Narrative patterns:**
- **Pattern A** (when prior career found): specific facts with "search results suggest" for uncertain attribution — one hedge, stated once. The rest reads as fact.
- **Pattern B** (genuinely no history found): "No prior roles were surfaced in public search for [Name]; however, a [title] at [Employer] implies [inference from seniority]..." — more useful to a consultant than pretending unknown data is known.

**`firm_aum_context`** always contains employer description with actual AUM figures. Career history is never padded into this field.

**`outreach_hook`** always references something specific — employer news, M&A activity, a tenure milestone, or the candidate's own career transition. Never ends with a generic close.

### research_log.json

Full audit trail: all search queries run, verification evidence with source URLs, scoring breakdown by criterion, and processing times per candidate.

---

## Environment Variables

```bash
ANTHROPIC_API_KEY=sk-ant-...     # Required — Claude Sonnet (claude-sonnet-4-20250514)
EXA_API_KEY=...                  # Required — neural people / career search
TAVILY_API_KEY=tvly-...          # Required — company / news search
```

Copy `.env.example` to `.env` and populate. All three keys are required at startup; missing any causes an immediate exit with a clear error message.

---

## Project Structure

```
ppp-candidate-research-agent/
├── run.py                  # CLI entry point
├── app.py                  # Streamlit web UI
├── candidates.csv          # Sample input (5 candidates)
├── output.json             # Generated output (schema-validated)
├── research_log.json       # Full audit trail
├── requirements.txt
├── .env.example
├── README.md
├── design_note.md          # Architecture rationale + next steps
├── architecture.md         # Detailed system architecture
│
├── src/
│   ├── agent.py            # Main orchestrator — coordinates all stages
│   ├── search.py           # 6-query fan-out: Exa (people) + Tavily (company/news)
│   ├── enrichment.py       # Claude synthesis + deterministic career fallback
│   ├── structuring.py      # Scoring-aware briefing generation + Pydantic validation
│   ├── scoring.py          # Weighted 6-criteria role-fit scoring (deterministic)
│   ├── verification.py     # Regex entity extraction + fuzzy identity verification
│   ├── cache.py            # Two-layer cache: search (30d TTL) + enrichment (24h TTL)
│   ├── batch.py            # Parallel processing with asyncio semaphore rate limiting
│   ├── prompts.py          # All Claude prompts — enrichment + structuring
│   ├── schemas.py          # Pydantic models for all inputs and outputs
│   ├── confidence.py       # Per-field confidence scoring (0–1, no LLM)
│   ├── pdf_export.py       # ReportLab PDF generation
│   └── config.py           # Settings + env loading
│
├── output/
│   ├── pdfs/               # Per-candidate PDF briefings
│   └── briefings.zip       # Bundled archive
│
├── .cache/                 # Two-layer runtime cache (excluded from git)
│   ├── *_search.json       # Raw search results (30-day TTL)
│   ├── *_enrichment.json   # Claude enrichment (24h TTL)
│   ├── *_briefing.json     # Structured briefings (24h TTL)
│   └── index.json          # Cache index
```

---

## Validation

```bash
python -c "
from src.schemas import OutputFile
OutputFile.model_validate_json(open('output.json').read())
print('Valid')
"
```

The CLI also runs this automatically after every processing run.

---

## Performance

| Run type | Time |
|---|---|
| 5 candidates, fresh run | ~2.5 minutes |
| Cached run (full hit) | ~5 seconds |
| `--no-cache` (Claude only) | ~2 minutes |

Batch optimisation: employer AUM data is pre-fetched once per unique employer (not per candidate), and up to 3 candidates are processed simultaneously via `asyncio.Semaphore(3)`.

---

## Limitations

- **Public data dependency.** Candidates with minimal online presence produce Pattern B narratives — honest inference from role title rather than fabricated specifics. This is by design; the system flags the gap rather than filling it.
- **Verification status.** Most candidates return LIMITED verification — the system demands machine-readable proof (exact source phrase from a snippet) before upgrading status. First-party LinkedIn API access would resolve this at scale.
- **Common names.** The system surfaces and explicitly resolves name ambiguity in the narrative (see Cathy Hales / Mercer disambiguation in the sample output), but disambiguation built on public search data has hard limits.
- **Australian funds management calibration.** Employer lists, AUM benchmarks, scoring rubrics, and vocabulary all reflect Australian AM. Adapting to another geography or sector is a configuration and prompt change, not an architectural one — but it is not zero effort.
- **Point-in-time only.** Research reflects data at the moment of processing. There is no live tracking or re-alerting.

---

## What I Would Build Next

**Feedback loop and signal capture.** The current system has no memory of outcomes. Recording which outreach hooks got responses, which narratives consultants corrected, and which scores they overrode — and using that to reinforce what works — turns a static tool into one that improves with use.

**Mandate-driven prospecting.** Given a role spec, automatically surface and rank candidates at target firms. Rather than researching a provided list, the agent identifies who to research in the first place.

**Longitudinal mobility tracking.** Flag candidates when they hit tenure milestones or when their employer announces a restructure, acquisition, or leadership change. Turns a one-time briefing into a live signal — outreach timed to a candidate's most receptive moment.

**Model tiering.** Scoring and verification are deterministic and run as code; the two Claude calls handle synthesis and language generation. Routing lighter tasks (validation, confidence scoring, tag extraction) to a smaller model reduces cost by ~40% at scale without touching output quality.

**LinkedIn API integration.** Current verification uses public search data and correctly marks most candidates as LIMITED. First-party profile data would lift verification confidence at scale and reduce the fallback rate.
