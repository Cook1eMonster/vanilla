# Vanilla

**A personal AI factory harness for Claude Code, Gemini CLI, and Antigravity — built so even non-programmers (from busy doctors to curious 9-year-olds) can build *and maintain* real production software.**

> New to terminals, GitHub, CI/CD, or DevOps? Start with the 3-minute plain-English **[Guide for Normal Humans](docs/GUIDE-FOR-HUMANS.md)** or run `vanilla explain`.

Vanilla wraps your AI coding agents (`claude`, `gemini`, and Antigravity) around **four pillars + a bounded CEO**:

- **Four Pillars + CEO**
  - **The Librarian** — local zero-GPU SQLite FTS5 + symbol outline + git co-change search, plus isolated reference shelves (like the 212-page `modern-web-guidance` stored on `shelf="web-guidance"` so it never bloats context).
  - **The Researcher** — employed whenever you ask, when an agent is unsure, or when external evidence better aligns with your goals. Plans a search strategy first, searches Google by default + authoritative public portals (GitHub/Stack Overflow/YouTube for software, PubMed/arXiv for science & medicine, primary portals for law/finance/engineering), eyeballs results, retries if weak without going too far (bounded 1–3 rounds), and returns a concise cited brief.
  - **The Accountant** — tracks GitHub Actions minutes (hosted vs self-hosted), measured AI token usage, weekly subscription allowances (Claude & Gemini), fixed subscriptions, monthly budget, current month's spend, and projected month-end expenses.
  - **The CEO** — reviews the weekly Librarian, Researcher, and Accountant reports + hardcoded self-audit gaps, hard-capped in Python at **<=2 clarification retours**, drafts long-term structural solutions (not band-aids), and hands goals over to the Coordinator.
  - **The Coordinator** — interactive session with a compact `<=100`-line clock-stamped state file, task sizing (20%–40% context window target), collision checks, and weekly read-only Executive Briefs.
- **Mature-Project Ops & Hardware Upkeep Autopilot** — `vanilla ops status|setup` lets your agents wire up **Dependabot**, **CI/CD**, **Sentry** (crash radar), **Resend** (app email), and **Domain/DNS/HTTPS** while keeping billing and legal ownership safely in your hands; `vanilla maintain` checks disk, RAM, GPU, Docker leftovers, CLI health, and Librarian shelves in one command.
- **Plain-English Glossary (`vanilla explain`)** — explains scary terms (`terminal`, `git`, `github`, `pull request`, `ci/cd`, `sentry`, `resend`, `dns`, `mcp`, `openspec`, etc.) in plain English anytime.
- **Instant Claude ↔ Gemini Switching & Allowance Failover** — switch primary CLI or any lane anytime (`vanilla switch gemini` / `vanilla switch claude`), with optional automatic failover in build lanes when one provider runs out of allowance.
- **12-Step Non-Skippable LangGraph Onboarding + Plain-Language Concept Guide** — explains unfamiliar concepts on demand (`? what is ci/cd`), discovers OS/environment and full hardware, installs hardware-matched reliable software (including OpenSpec), assists with GitHub account & starter CI/CD setup, estimates initial monthly costs & sets your budget, configures lanes & the 5-step weekly routine, and persists progress in SQLite so no step can ever be skipped.
- **Clock & Calculator MCP Tools** — gives the model exact host time (`clock_now`, `clock_diff`) and a safe AST deterministic calculator (`calculate`) so it never guesses durations, counts, percentages, or token math.
- **Built-in Honesty & Conciseness Posture** — every generated `CLAUDE.md` and `GEMINI.md` enforces:
  > *"Be very concise, be brutally honest, if you don't know an answer just say so."*
- **Dynamic Build Lanes** — add, remove, list, run, and watch parallel build lanes (`STOP-CHAIN`, `CHAIN-STOP:`, `HOLD`, retry & rate-limit backoff) across Linux, macOS, WSL, and Windows.
- **Out-of-the-Box Engineering Guardrails** — enforces **OpenSpec** (auto-installed if missing at discovery), stores the 212-page **`modern-web-guidance`** guide on an isolated **Librarian reference shelf** (`search_docs(..., shelf="web-guidance")` — pulled out only when needed so it never bloats context), enforces **moderate FP & pragmatic DDD**, and requires every PR to pass **Code Simplification → Code Review** before pushing or opening.
- **5-Step Weekly Routine (plain Python cron — acyclic & contained)** — (1) **Head Librarian** → (2) **Weekly Researcher** (CVEs/Dependabot, tech-stack updates, **AI model context-window check with 20%–40% lane sizing budgets**) → (3) **Weekly Accountant** (monthly budget, spend, Actions minutes, tokens & weekly allowances) → (4) **The CEO** (reviews all 3 reports + hardcoded self-audit gaps, hard-capped at **<=2 clarification retours**, drafts long-term structural strategy, hands over to Coordinator) → (5) **Read-Only Coordinator Site Check** (1-page Executive Brief & assembly-lane plan for your sign-off).
- **Hardcoded Self-Audit & Anti-Hallucination Containment** — Librarian, Researcher, and Accountant each end their weekly brief with mandatory **`Conclusion: Identified Gaps & Improvement Proposals`** pairing an **immediate fix** with a **structural prevention**. Python-enforced loop caps (`MAX_CEO_RETOURS = 2`), read-only authority boundaries, fingerprint deduplication, and owner approval gates prevent runaway agent loops.
- **Light Metrics, Workflow Observer & Improvement Requests** — collects lightweight metrics over time, surfaces evidence-backed improvement proposals, and tracks your own improvement requests.

---

## Quickstart

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/) (plus at least one of [Claude Code](https://docs.anthropic.com/en/docs/claude-code) or [Gemini CLI](https://github.com/google-gemini/gemini-cli)).

```bash
git clone https://github.com/Cook1eMonster/vanilla.git
cd vanilla
uv sync
uv run vanilla onboard
```

### Non-interactive quick test

```bash
uv run vanilla onboard --yes --project /path/to/your/repo
uv run vanilla doctor
uv run vanilla status
```

---

## The 12-Step LangGraph Onboarding Sequence

Vanilla uses a compiled LangGraph `StateGraph` with SQLite checkpointing (`~/.vanilla/onboarding.sqlite`). Every node enforces prerequisites so **no step can be skipped**; if you exit midway, running `vanilla onboard` again resumes at the exact next step. Type `? <concept or question>` at any prompt for a plain-language glossary hit or live Claude/Gemini explanation.

1. **`welcome_and_overview`** — Explains the four pillars (Librarian, Researcher, Accountant, Coordinator), switchable lanes, the 5-step weekly routine, Clock & Calculator, and light metrics.
2. **`discover_environment`** — Detects OS/WSL, shell, Python, `git`, `gh`, `docker`, `uv`, `node`, `openspec`, `claude`, and `gemini`.
3. **`discover_hardware`** — Measures CPU model & cores/threads, GPUs & VRAM/driver/power cap, RAM, and disk, then computes safe lane concurrency, per-lane test workers, and hardware tier.
4. **`discover_objectives`** — Sets your primary CLI (`claude`, `gemini`, or `both`), auto-failover preference, communication style, goals, and approval boundaries.
5. **`provision_software`** — Plans the most reliable versions of missing software matching your OS package manager and hardware tier (Node LTS, Git, `gh`, `uv`, OpenSpec, `modern-web-guidance`, Claude Code, Gemini CLI, and optional CUDA/MPS GPU embeddings only on capable GPUs), with explicit confirmation before installing.
6. **`discover_project`** — Inspects your first repository and adapts behavior to its type (`greenfield`, `brownfield`, `growth`, `mature`, `maintenance`).
7. **`setup_github_and_cicd`** — Checks `gh auth status`, walks through creating a GitHub account & logging in if needed, and offers to generate a stack-matched `.github/workflows/ci.yml` starter pipeline.
8. **`configure_lanes`** — Reviews hardware-recommended lanes and lets you add or remove lanes interactively.
9. **`configure_budget_and_accounting`** — Sets currency, monthly budget, fixed subscriptions (Claude, Gemini, etc.), and Actions runner type, then prints an initial monthly cost estimate.
10. **`configure_weekly_routine`** — Agrees on the schedule and scope for the 5-step weekly chain (Head Librarian → Researcher → Accountant → CEO → Coordinator Site Check) plus optional extra watch topics.
11. **`configure_tools_and_rules`** — Enables Clock, Calculator, Researcher, Librarian mode, moderate FP & pragmatic DDD, light metrics, and the core honesty/conciseness rule.
12. **`review_and_apply`** — Summarizes every choice, writes `~/.vanilla/config.yaml`, generates `CLAUDE.md`, `GEMINI.md`, MCP configs, clock hooks, queue templates, and starter `ci.yml`, and builds initial Librarian indexes (project + detected reference shelves such as `web-guidance`).

---

## Core Commands

```bash
# Plain-English help, hardware upkeep & mature-project ops autopilot
vanilla explain [term]
vanilla maintain [--apply]
vanilla ops status
vanilla ops setup dependabot --apply
vanilla ops setup ci --apply
vanilla ops setup sentry|resend|domain

# Onboarding, hardware-matched setup, switching & health
vanilla onboard [--reset] [--yes] [--project PATH]
vanilla setup [--apply] [--agents claude,gemini] [--with-gpu-librarian] [--register-mcp]
vanilla switch gemini [--lane primary] [--all-lanes] [--auto-failover]
vanilla switch claude
vanilla doctor
vanilla status
vanilla sync-files

# The Researcher (strategy-first, Google + domain portals)
vanilla research "fastapi websocket memory leak" --domain software
vanilla research "postoperative nausea prophylaxis guidelines" --domain medical
vanilla research "your topic" --plan-only

# Dynamic build lanes
vanilla lanes list
vanilla lanes add mobile --agent gemini --create-queue
vanilla lanes remove mobile
vanilla lanes run primary [--once] [--agent claude|gemini] [--dry-run]
vanilla lanes watch [--once]

# Interactive Coordinator
vanilla coordinator start [--agent claude|gemini] [--remote-control]
vanilla coordinator save-state .coordinator-state/coordinator-state.md

# The Accountant (budgets, spend, GitHub Actions minutes, weekly allowances)
vanilla account report [--month YYYY-MM]
vanilla account set-budget 150 --currency EUR
vanilla account add-subscription "Claude Max" 100 --provider claude
vanilla account log-expense 14.50 "Staging DB" --provider gcp --category cloud
vanilla account log-allowance claude 60 --note "mid-week check"

# Weekly 5-step routine & OS scheduling
vanilla routine head-librarian [--skip-agent]
vanilla routine research [--skip-network]
vanilla routine accountant [--skip-gh]
vanilla routine ceo [--skip-agent]
vanilla routine site-check [--skip-agent]
vanilla routine weekly [--skip-agent] [--skip-network]
vanilla routine schedule

# MCP server & direct tools (including isolated Librarian shelves)
vanilla mcp serve --transport stdio
vanilla mcp serve --transport streamable-http
vanilla tools clock [--tz UTC]
vanilla tools calc "pct(190000, 1000000)"
vanilla tools shelves
vanilla tools refresh [--shelf web-guidance]
vanilla tools search "authentication"
vanilla tools search "dialog light dismiss" --shelf web-guidance

# Light metrics, autonomous observations & user improvement requests
vanilla metrics --days 7
vanilla observe --days 14
vanilla improve request "Add desktop notifications on CHAIN-STOP"
vanilla improve list
vanilla improve accept 1
vanilla improve apply 1
vanilla improve dismiss 2
```

---

## Connecting Vanilla MCP to Claude Code and Gemini CLI

After onboarding, Vanilla generates ready-to-use snippets under `~/.vanilla/generated/`:

- **Claude Code (stdio):**
  ```bash
  claude mcp add --scope user vanilla -- uv run --directory /path/to/vanilla vanilla mcp serve --transport stdio
  ```
- **Claude Code (shared HTTP daemon):**
  ```bash
  vanilla mcp serve --transport streamable-http
  claude mcp add --transport http --scope user vanilla http://127.0.0.1:8766/mcp
  ```
- **Gemini CLI:** Merge `~/.vanilla/generated/gemini-mcp-stdio.json` (or `gemini-mcp-http.json`) into `~/.gemini/settings.json`, and copy `~/.vanilla/generated/GEMINI.md` into your workspace or `~/.gemini/GEMINI.md`.

---

## Project-Type Behavior Presets

| Project Type | Librarian Zoom-In | Caller / History Checks | Context Target (Flag) | Posture |
|---|---|---|---|---|
| `greenfield` | Off (read directly) | Optional | 20–40% (45%) | Fast iteration on small repos |
| `brownfield` | On | Both required | 20–40% (45%) | Map hidden coupling before editing |
| `growth` | On | Callers required | 20–40% (45%) | Denoising search + lane collision checks |
| `mature` | On (tight excerpts) | Both required | 20–35% (40%) | Regression prevention & strict guardrails |
| `maintenance` | On (tight excerpts) | Both required | 20–35% (40%) | Minimal surgical diffs, failing test first |

---

## Role Playbooks

- [Head Librarian](docs/playbooks/head-librarian.md)
- [Researcher](docs/playbooks/researcher.md)
- [Accountant](docs/playbooks/accountant.md)
- [CEO & Containment Guardrails](docs/playbooks/ceo.md)
- [Coordinator](docs/playbooks/coordinator.md)
- [Weekly Coordinator Site Check](docs/playbooks/site-check.md)

---

## Development

```bash
uv sync
uv run pytest -v
uv run ruff check src tests
```

See [ARCHITECTURE.md](ARCHITECTURE.md) and [CONTRIBUTING.md](CONTRIBUTING.md) to get involved. MIT Licensed.
