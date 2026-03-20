# Design Note — PPP Candidate Research Agent

## The Problem

Executive search firms like PPP spend 2–3 hours per candidate on manual research before a single outreach call is made. For a 20-candidate longlist, that is 40–60 hours of work that looks like reading: scanning LinkedIn, cross-referencing fund performance announcements, checking who has been quoted in the AFR lately, and building a narrative that makes the outreach feel informed rather than cold.

The bottleneck is not information access. It is judgment under uncertainty. You have a name and an employer — sometimes that is all — and you need to produce a briefing that reads like it came from someone who already knew the market.

Most AI tools fail here for a simple reason: they conflate retrieval with verification. Anyone can ask a language model to summarise a LinkedIn profile. The hard part is knowing whether Andrew Swan at Pendal is the same Andrew Swan who spent nine years at BlackRock — or a different person entirely. Harder still: knowing when you genuinely cannot tell, and saying so clearly rather than inventing confidence.

---

## Why I Designed It This Way

My first instinct was to do what most people do: pipe a name into a search engine, feed the results to an LLM, and ask it to write a summary. I got something back. It looked plausible. But when I stress-tested it — candidates with common names, candidates with thin public profiles, candidates who had changed careers — it fell apart quickly. The model would either fabricate continuity or hedge so aggressively the briefing became useless. Both failure modes would be immediately obvious to a recruiter who knows the market.

So I stepped back and asked what a good researcher actually does. They run multiple searches, triangulate across sources, flag when something looks like a different person, and tell the reader what they couldn't confirm. The system I built is my attempt to make that process explicit and reproducible.

The core pipeline is three stages: **search, enrich, structure.** Each stage has a deterministic layer sitting beneath it that the LLM cannot override. That was my guiding constraint — every claim in the output either comes from found data or is labelled as an estimate. Nothing is invented silently.

---

## The Search Layer

The first thing I learned is that a single search query is not enough. Exa — which I chose for its neural search optimised around professional profiles — is non-deterministic. The same query on different runs returns meaningfully different results. In my early testing, Andrew Swan's BlackRock background appeared on some runs and not others depending on how the query was phrased.

My solution was **multi-query fan-out**: six searches fire in parallel for each candidate, three of them targeting career history from different angles. A current-role anchor query, a broad career history sweep, and a targeted tier-1 employer sweep — `"Andrew Swan BlackRock JPMorgan Goldman Sachs Macquarie..."`. If any one formulation misses, another covers it. Results are URL-deduplicated and merged before Claude sees them.

I chose a hybrid search stack deliberately. Exa is better for people-centric queries — it indexes professional bios and conference speaker pages in ways general web search does not. Tavily is better for structured factual retrieval — AUM figures, acquisition announcements, fund outflow data. Using both means the employer context section draws on a different signal source than the career history section, which matters when you need both to be accurate.

---

## The Enrichment Problem — and Why Prompts Alone Were Not Enough

Getting Claude to synthesise search results was not the hard part. Getting it to do so *consistently* was.

The failure mode I kept hitting: Claude would see two mentions of someone with the same name in different roles and decide they were different people. Andrew Swan as an Asian equities analyst at BlackRock and Andrew Swan as Head of Distribution at Pendal — Claude would hedge so hard it would leave `career_facts` empty, throwing away data I had actually found. A prompt fix helped at the margins but could not fully override the model's caution about identity attribution. Prompt engineering cannot guarantee determinism across runs.

My solution was a **deterministic career fallback** that runs as code after Claude's synthesis step. If `career_facts` is empty, the code scans raw search snippets directly: any snippet mentioning the candidate's surname alongside a tier-1 employer name (BlackRock, JPMorgan, Macquarie, etc.) or a career-signal verb (joined, appointed, promoted, head of) gets injected with an explicit label — `"SEARCH DATA — attribution uncertain."` Claude's judgment cannot silently discard data I found. The fallback fires, the field gets populated, and the structuring step knows to hedge appropriately.

I also added an industry filter to the fallback after I discovered a different problem: a search for "Cathy Hales" was returning snippets about a Cathy Hales who worked in retail management — not the Perpetual candidate. The filter rejects snippets with non-FS industry terms (toys, hospitality, construction) unless they also contain financial services context. That is how the briefing caught the Mercer/Perpetual name collision and surfaced it explicitly rather than contaminating the narrative.

---

## The Structuring Layer — Honest Uncertainty Over False Precision

By the time the structuring step runs, I know exactly what I found and what I did not. My design choice here was to encode that distinction directly in the output rather than smooth it over.

I settled on two explicit narrative patterns:

**Pattern A** — when any prior career data was found, even uncertain: write the specific facts and hedge inline. *"Search results suggest Swan spent approximately 9 years at BlackRock across Asian equities before moving into distribution."* One hedge, stated once. The rest reads as fact.

**Pattern B** — when search returned nothing on prior career: lead with the role-inference and name the gap. *"No prior roles were surfaced in public search for Ennis; however, a Director of Distribution at Fidelity International implies 10+ years of Australian wholesale and institutional experience."* This is more useful to a consultant than pretending I know something I do not. Fidelity's 50+ year presence in Australia is real information even when the individual's history is not publicly available.

Every field is validated deterministically after Claude generates it. Tenure is calculated from explicit dates in the research — Swan's "since 2022" produces 4.0 years; Thomas's recent BDM transition produces 0.8 years. If no date exists, the PDF shows `~3.0 yrs (est.)` rather than a precise-looking invented number. AUM figures are specific and sourced. Outreach hooks are checked for sentence completeness and can never end with a generic close.

---

## Scoring — Deterministic Before It Reaches the LLM

I was uncomfortable with asking Claude to score role fit freeform. In testing, it would converge on 6 or 7 for almost every candidate regardless of actual fit — the path-of-least-resistance middle. That tells a consultant nothing.

My approach: score the candidate deterministically before Claude sees them, across six weighted criteria — years of experience, institutional track record, network reach, team leadership, product knowledge, Australian market profile. Each criterion evaluates keyword evidence from the enriched text and returns EXCEEDED / FULLY_MET / PARTIAL / NOT_MET with the exact evidence string. The pre-computed breakdown is passed into Claude's structuring prompt as context. Claude validates and justifies the score rather than inventing one.

I also wrote explicit score anchors into the prompt — tied to distribution tenure, not just title. A candidate who has held Head of Distribution for 3+ years scores 7–8 regardless of prior background (the investment-to-distribution arc is a differentiator, not a gap). A candidate with an investment career and a recent BDM title scores 4–5. This produced the spread I wanted across the five candidates: 4, 6, 6, 8, 8 — each score traceable to a named anchor.

---

## The Cache Architecture

I built two separate cache layers because search and synthesis have different cost and stability profiles.

Search results are expensive (rate-limited external APIs), stable over 30 days, and independent of prompt changes. Claude synthesis is cheap relative to search, fast to re-run, and directly improved by every prompt iteration. Conflating them into a single cache would mean that every time I refined a prompt during development, I had to burn search API quota to test it.

The separation gives three practical modes:

| Command | What runs |
|---|---|
| `python run.py candidates.csv` | Full cache — instant |
| `--no-cache` | Re-runs both Claude calls against cached search results |
| `--fresh-search` | Full live run — six new searches per candidate, then both Claude calls |

An evaluator running the tool for the first time gets the full fan-out search. A developer iterating on prompts reruns synthesis in seconds without touching search quota.

---

## What the Output Actually Looks Like

Five candidates. One `output.json` validating against a Pydantic schema. Each record contains:

| Field | What it is |
|---|---|
| `career_narrative` | 150–600 chars. Specific facts with appropriate hedging, or explicit inference if nothing was found |
| `firm_aum_context` | Employer AUM and market context — deliberately separated from career narrative |
| `mobility_signal` | Score 1–5 with rationale grounded in employer news, tenure context, and candidate-specific signals |
| `role_fit` | Score 1–10 with criterion breakdown and named scoring anchor |
| `outreach_hook` | One sentence. References something specific to this candidate or their employer's situation. Never generic |
| `experience_tags` | 3–10 structured tags for downstream filtering or CRM ingestion |

PDF briefings include a recommendation badge — PRIORITY CALL / CALL NOW / CONSIDER / ASSESS FIRST / HOLD — derived from role fit and mobility together, not just one score. Processing time: 5 candidates in under 3 minutes on a single machine.

---

## What I Would Build Next

The current system has no feedback loop. A consultant reads the briefing, makes the call, and the outcome is invisible to the pipeline. The most valuable next layer is signal capture — recording which outreach hooks got responses, which narratives consultants corrected, which scores they overrode — and using that to reinforce what works. A tool that improves with use is a fundamentally different product from one that stays static.

Beyond that: **model tiering** (scoring and verification are deterministic enough to route to a smaller model — roughly 40% cost reduction at scale), **mandate-driven prospecting** (given a role spec, automatically surface and rank candidates at target firms), and **longitudinal mobility tracking** (flag candidates when they hit tenure milestones or when their employer announces a restructure — turning a one-time briefing into a live signal).

The verification layer would also get meaningfully stronger with LinkedIn API access. Current verification uses public search data and correctly marks most candidates as LIMITED — because the system demands machine-readable proof before upgrading status. First-party data would resolve that at scale.

---

## Where It Falls Short

Professionals with minimal public footprint produce thinner briefings. Jason Ennis — Director of Distribution at Fidelity — is a real example: the role is confirmed, the firm context is strong, but no prior career history surfaced publicly. The briefing is honest about that. It is still more useful than a blank or a hallucination, but it is not the same depth as Andrew Swan or Nikki Thomas.

Common names remain a genuine challenge. The system surfaces and explicitly resolves ambiguity (the Cathy Hales/Mercer disambiguation is a real output from this run), but disambiguation logic built on public search data has limits that first-party verification would fix.

The pipeline is calibrated for Australian funds management. Sector vocabulary, employer lists, AUM benchmarks, and scoring rubrics all reflect that context. Adapting to another geography or sector is possible — it is a configuration and prompt change, not an architectural change — but it is not free.
