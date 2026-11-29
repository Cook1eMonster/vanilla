# The Researcher Playbook

Vanilla's third pillar alongside the **Librarian** (internal codebase memory) and the **Coordinator** (planning & operations). Works with both Claude Code and Gemini CLI via CLI (`vanilla research`) and MCP (`research_plan`, `research_topic`).

## When to Employ the Researcher

1. **User asks directly** (`vanilla research "<topic>"` or in chat).
2. **Uncertainty** — whenever an agent is unsure about an external library, bug, API, scientific/medical fact, or standard. Research instead of guessing.
3. **Goal alignment** — whenever a quick external check will steer a design or decision closer to the user's goals.

## How Every Research Run Works

1. **Plan strategy first** (`research_plan`): Classify the domain and pick the highest-signal portals BEFORE running any search:
   - **Software**: Google (default) + GitHub Issues/Discussions, Stack Overflow, dev forums, YouTube
   - **Medical**: Google + PubMed (NIH E-utilities), PMC, Cochrane, ClinicalTrials.gov
   - **Science**: Google + arXiv, PubMed, bioRxiv/medRxiv
   - **Engineering / Legal / Finance**: Google + primary public portals (NIST, RFC Editor, IEEE, EUR-Lex, Cornell LII, SEC EDGAR, FRED)
2. **Execute & eyeball**: Score results for relevance and source diversity, deduplicate URLs, keep only the top concise hits.
3. **Bounded persistence**:
   - If Round 1 returns strong multi-source evidence, stop immediately.
   - If evidence is weak, broaden/re-angle the queries and retry (doesn't give up too early).
   - Hard ceiling at `max_rounds` (default `3`) — never goes down rabbit holes.
4. **Concise, honest brief**: Return key findings with inline URLs, confidence rating, and an explicit **"Gaps / Could Not Verify"** section. Never invent facts when sources are thin.
