# Architecture — PPP Candidate Research Agent

## Overview

The agent transforms a CSV of candidate names and employers into structured recruiter briefings via a three-stage pipeline: **search → enrich → structure**. Each stage is independently cacheable. The design prioritises two properties: *data integrity* (every claim is either sourced or explicitly flagged as estimated) and *search robustness* (multi-query fan-out and a deterministic fallback prevent non-deterministic search APIs from silently dropping data).

---

## Directory Layout

```
Candidate-Agent/
├── run.py                  # CLI entry point
├── app.py                  # Streamlit web UI
├── candidates.csv          # Input: one row per candidate
├── output.json             # Primary deliverable
├── research_log.json       # Audit trail of every API call and decision
├── requirements.txt
├── README.md
├── design_note.md
├── architecture.md         # This file
│
├── src/
│   ├── agent.py            # Orchestrator — wires all stages together
│   ├── batch.py            # Concurrency manager + employer pre-fetch
│   ├── cache.py            # Two-layer file cache (search + briefing)
│   ├── config.py           # Settings dataclass (env vars + paths)
│   ├── confidence.py       # Per-field data quality scoring
│   ├── enrichment.py       # Stage 1: search, verify, Claude synthesis
│   ├── prompts.py          # All Claude prompt strings + builder functions
│   ├── pdf_export.py       # ReportLab PDF generation
│   ├── schemas.py          # All Pydantic models
│   ├── scoring.py          # Deterministic weighted role-fit scoring
│   ├── search.py           # Hybrid Exa + Tavily search stack
│   ├── structuring.py      # Stage 2: Claude structuring + validation
│   └── verification.py     # Deterministic entity-relationship extraction
│
├── output/
│   └── pdfs/               # Generated one-page PDF briefings (one per candidate)
└── .cache/                 # Runtime cache (excluded from git)
```

---

## Data Flow

```
candidates.csv
      │
      ▼
CandidateResearchAgent.process_csv()                      [agent.py]
  │
  ├── pandas.read_csv() → list[CandidateInput]
  │
  └── BatchProcessor.process_batch()                      [batch.py]
        ├── Pre-fetch employer AUM via Tavily (parallel)  [batch.py]
        └── asyncio.Semaphore(3) — up to 3 candidates simultaneously
              │
              └── process_candidate() per candidate       [agent.py]
                    │
                    ├─ [HIT] cache.get_briefing()         [cache.py] → return immediately
                    │
                    ├─ [HIT] cache.get_search_results()   [cache.py] → skip live search
                    │
                    ├─ [MISS] search_and_verify()         [enrichment.py]
                    │         ├── 6-query fan-out search  [search.py]
                    │         └── entity extraction       [verification.py]
                    │
                    ├── cache.save_search_results()
                    │
                    ├── enrich_from_search()              [enrichment.py]
                    │     ├── Claude API call #1          [prompts.py]
                    │     └── _inject_career_fallback()
                    │
                    ├── structure_candidate()             [structuring.py]
                    │     ├── calculate_role_fit_score()  [scoring.py]
                    │     ├── Claude API call #2          [prompts.py]
                    │     └── _validate_and_fix()
                    │
                    ├── calculate_field_confidence()      [confidence.py]
                    │
                    └── cache.save_briefing()

  → OutputFile (list[CandidateBriefing])
  → write output.json
  → write research_log.json
```

---

## Stage 1 — Search & Verify (`search.py`, `verification.py`)

### Multi-Query Fan-Out

Six queries fire in parallel per candidate using `asyncio.gather`. Three complementary formulations target career history; running them in parallel makes the pipeline robust to Exa's non-deterministic neural search (a query that misses on one run will likely succeed on another or be covered by a sibling query).

| # | Type | API | Query pattern | Purpose |
|---|---|---|---|---|
| 1 | `career` | Exa | `"{name} {title} {employer}"` | Identity anchor at current role |
| 2 | `career_history` | Exa | `"{name} Australia funds management career history"` | Broad prior-career sweep |
| 3 | `career_prior` | Exa | `"{name} BlackRock JPMorgan Goldman Sachs Macquarie UBS…"` | Tier-1 employer sweep |
| 4 | `candidate_news` | Exa | `"{name} appointed promoted speaker 2024 2025 2026"` | Recent mobility signals |
| 5 | `company` | Tavily | `'"{employer}" AUM "assets under management" Australia'` | Firm AUM and market position |
| 6 | `employer_news` | Tavily | `'"{employer}" news 2025 2026 restructure acquisition leadership'` | Employer instability signals |

Results 1–3 are URL-deduplicated and merged into a single `career_results` list. Results 4–6 remain in typed buckets (`candidate_news_results`, `company_results`, `employer_news_results`).

### Verification (deterministic, no LLM)

Five regex patterns extract `(name, title, company)` triples from every snippet. Each match is scored by fuzzy similarity (Python `SequenceMatcher`) on name, company, and title independently. Matches above the threshold produce an `EntityRelationship` with the **exact source phrase** — machine-readable proof. Status thresholds:

| Status | Condition |
|---|---|
| `VERIFIED` | ≥ 2 matches at confidence ≥ 0.8 |
| `PARTIAL` | ≥ 1 high-confidence or ≥ 2 medium-confidence matches |
| `LIMITED` | No qualifying matches |

The verification status and top evidence phrases are injected into both Claude prompts, directly influencing how Claude hedges its claims.

---

## Stage 2 — Enrichment (`enrichment.py`, `prompts.py`)

Claude call #1 synthesises raw search results into four structured sections:

- **`career_facts`** — prior employers, titles, dates with source attribution
- **`current_role_details`** — current position specifics
- **`employer_context`** — AUM, business type, market position
- **`timing_signals`** — recent news affecting candidate mobility

The prompt enforces explicit rules: no fabrication, wrong-person contamination detection (non-FS industry terms trigger exclusion), name disambiguation when multiple people share a name, and a clear distinction between verified facts and uncertain inferences.

### Deterministic Career Fallback

After Claude's synthesis, `_inject_career_fallback()` checks whether `career_facts` is empty. If it is, the fallback scans raw `career_results` snippets programmatically:

1. Snippet must mention the candidate's surname.
2. Snippet must mention a tier-1 employer (BlackRock, JPMorgan, Macquarie, Perpetual, etc.) or a career-signal verb (joined, appointed, promoted, head of, etc.).
3. **Industry filter**: snippets containing retail/hospitality/non-FS terms without any FS context are discarded to prevent wrong-person contamination.

Qualifying snippets (up to 4) are injected into `career_facts` with the label `"SEARCH DATA — career history found but attribution uncertain."` The structuring prompt knows to treat this label as a Pattern A signal — facts to hedge with "search results suggest", not to ignore.

---

## Stage 3 — Scoring & Structuring (`scoring.py`, `structuring.py`)

### Role-Fit Scoring (deterministic, no LLM)

Six weighted criteria are evaluated by keyword counting and regex over the full enriched text:

| Criterion | Weight | Evaluation method |
|---|---|---|
| `years_experience` | 0.20 | Regex year extraction, threshold comparison |
| `institutional_track_record` | 0.20 | Keyword matching |
| `network_reach` | 0.15 | Keyword matching |
| `team_leadership` | 0.15 | Keyword matching |
| `product_knowledge` | 0.15 | Keyword matching |
| `market_profile` | 0.15 | Keyword matching |

Each criterion scores `EXCEEDED` (1.2× multiplier) / `FULLY_MET` / `PARTIAL` / `NOT_MET`. The weighted total is scaled to 1–10, with a −0.5 or −1.0 penalty for PARTIAL or LIMITED verification respectively. The full `RoleFitBreakdown` is serialised into Claude's structuring prompt as context, giving the LLM a transparent starting point with per-criterion evidence to validate and justify.

### Claude Structuring (call #2)

Claude receives: candidate identity, all enrichment sections, raw search snippets, source URLs, pre-computed scoring breakdown, and verification status. The prompt contains:

- **Role specification**: Head of Distribution / National BDM, mid-tier Australian active AM, $5–20B AUM
- **Score anchors**: clearly defined score tiers (8–10, 6–7, 5–6, 3–4, 1–2) with descriptions tied to distribution tenure and background
- **Pattern A / B** narrative rules: Pattern A when any prior career facts exist; Pattern B only when genuinely empty
- **Tenure calculation**: must derive from explicit dates in research; `null` if no date found
- **Differentiation mandate**: scores must span at least 4 points across candidates; defaulting to 6 is flagged as non-analysis

### Post-Structuring Validation (`_validate_and_fix`)

Claude's JSON output is validated and corrected deterministically before Pydantic model validation:

| Field | Validation rule |
|---|---|
| `career_narrative` | 150–600 chars; fallback generated from enriched data if missing |
| `experience_tags` | 3–10 items; inferred from enriched text if missing |
| `firm_aum_context` | 20–300 chars; AUM extracted from raw snippets if Claude is vague |
| `mobility_signal.rationale` | 20–300 chars |
| `role_fit.justification` | 50–500 chars |
| `outreach_hook` | 30–300 chars; truncation at last sentence boundary, not mid-word |
| `tenure_years` | Calculated from explicit dates via `_infer_tenure()`; recent-transition language → 0.8; unverified → 3.0 default |

---

## Two-Layer Cache (`cache.py`)

| Layer | Key files | TTL | Cleared by |
|---|---|---|---|
| **Search cache** | `{key}_search.json` | 30 days | `--clear-all-cache` only |
| **Enrichment/briefing cache** | `{key}_enrichment.json`, `{key}_briefing.json`, `{key}_confidence.json` | 24 hours | `--no-cache`, `--clear-cache`, `--fresh-search` |

**Cache key**: `SHA-256(candidate_id|full_name|employer|title)[:16]` — stable across re-runs for the same candidate.

The separation allows targeted re-runs:
- `--no-cache`: re-synthesises with both Claude calls against cached search results — cheap development iteration
- `--fresh-search`: full re-run, all six live API queries + both Claude calls

---

## Confidence Scoring (`confidence.py`)

After structuring, `calculate_field_confidence()` computes per-field `FieldConfidence` objects (score 0–1, basis: `verified` / `inferred` / `estimated`) and a weighted overall score:

| Field | Weight |
|---|---|
| `career_narrative` | 25% |
| `role_fit` | 25% |
| `mobility_signal` | 20% |
| `tenure_years` | 15% |
| `firm_aum_context` | 15% |

Penalties: −0.15 for LIMITED verification, −0.05 for PARTIAL. No LLM is involved.

---

## Key Schemas (`schemas.py`)

```
CandidateInput          CSV row (name, employer, title, linkedin_url)
SearchResults           4 typed buckets of SearchResult objects
VerificationResult      status + evidence[] (EntityRelationship with exact phrase)
EnrichedCandidate       Claude synthesis + raw search data
RoleFitBreakdown        total_score (1-10) + list[CriterionScore]
CandidateBriefing       Final output schema — validated by Pydantic
OutputFile              Root of output.json — list[CandidateBriefing]
CandidateConfidence     Per-field FieldConfidence + overall composite
ResearchLog             Full audit trail of every run
```

---

## External APIs

| Provider | SDK | Usage per candidate | Role |
|---|---|---|---|
| **Anthropic Claude** | `anthropic` | 2 API calls | Call #1: enrichment synthesis. Call #2: briefing structuring. Model: `claude-sonnet-4-20250514` |
| **Exa** | `exa_py` | 4 queries | Neural people search — career history, mobility signals. Wrapped in `run_in_executor` (sync SDK) |
| **Tavily** | `tavily` | 2 queries + employer pre-fetch | Factual web + news search — AUM context, employer news |

All three keys are required at startup; missing any causes immediate exit with a clear error.

---

## CLI Reference (`run.py`)

| Flag | Effect |
|---|---|
| `csv_file` | Input CSV (default: `candidates.csv`) |
| `--output` / `-o` | Output JSON path (default: `output.json`) |
| `--no-cache` | Re-run Claude synthesis; reuse 30-day search cache |
| `--fresh-search` | Re-run all live searches + all Claude calls |
| `--clear-cache` | Wipe enrichment/briefing cache; preserve search cache. Exit |
| `--clear-all-cache` | Wipe all cache including search results. Exit |
| `--generate-pdfs` | Generate PDFs after pipeline completes |
| `--pdfs-only` | Regenerate PDFs from existing `output.json` — no pipeline re-run |
| `--verbose` / `-v` | Set log level to DEBUG |

---

## Web UI (`app.py`)

Streamlit app with three tabs:

- **Upload** — CSV preview, "Generate Briefings" button, real-time progress bar
- **Results** — per-candidate cards with all briefing fields, scoring breakdown, download buttons (JSON / PDF ZIP / research log)
- **Research Log** — per-candidate audit view: search queries run, verification evidence, processing time

Run with: `streamlit run app.py`

---

## Design Decisions

**Why hybrid search (Exa + Tavily)?**  
Exa's neural search indexes professional bios and LinkedIn profiles — strong for people-centric queries. Tavily is optimised for factual web and news retrieval — strong for company AUM and current events. Using both covers the full information need.

**Why deterministic scoring before Claude?**  
The scoring rubric is passed to Claude as context, not as a free-form question. This prevents Claude from inventing scores; it validates and explains a pre-computed result instead. The scoring is also auditable without any LLM involvement.

**Why a career fallback rather than just a better prompt?**  
Prompt engineering cannot fully override LLM over-caution about identity attribution. The fallback is code — it runs the same way every time regardless of Claude's disposition on any given call. It also makes the data path transparent: if a snippet made it into `career_facts`, it came from real search results, not from the model's training data.

**Why two cache layers with different TTLs?**  
Search results are expensive (rate-limited external APIs) and stable over 30 days for the same candidate. Claude synthesis is cheap relative to search and benefits from prompt improvements mid-development. Separating them means `--no-cache` gives a fresh synthesis without burning search API quota.
