# Vanilla

**A personal AI factory harness for Claude Code, Gemini CLI, and Antigravity — built so even non-programmers (from busy doctors to curious 9-year-olds) can build *and maintain* real production software.**

> New to terminals, GitHub, CI/CD, or DevOps? Start with the 3-minute plain-English **[Guide for Normal Humans](docs/GUIDE-FOR-HUMANS.md)** or run `vanilla explain`.

Vanilla wraps your AI coding agents (`claude`, `gemini`, and Antigravity) around **four pillars + a bounded CEO**:

- **Multi-Project Workspaces (`vanilla projects`) with Strict Per-Repo Isolation** — work on multiple GitHub repos from one Vanilla install (`vanilla projects add|list|use|info|remove`). Every project gets its own separate Librarian SQLite database (`~/.vanilla/librarian/<project>.sqlite` — zero mingling of books across repos!), its own lanes, its own Studio mockups/blueprints/Kanban, and its own Coordinator inbox (`~/.vanilla/projects/<project>/`), while sharing your hardware profile, credentials, Accountant budget, and shared reference shelves (`web-guidance`).
- **Four Pillars + CEO**
  - **The Librarian** — local zero-GPU SQLite FTS5 + symbol outline + git co-change search, plus isolated reference shelves (like the 212-page `modern-web-guidance` stored on `shelf="web-guidance"` so it never bloats context).
  - **The Researcher** — employed whenever you ask, when an agent is unsure, or when external evidence better aligns with your goals. Plans a search strategy first, searches Google by default + authoritative public portals (GitHub/Stack Overflow/YouTube for software, PubMed/arXiv for science & medicine, primary portals for law/finance/engineering), eyeballs results, retries if weak without going too far (bounded 1–3 rounds), and returns a concise cited brief.
  - **The Accountant** — tracks GitHub Actions minutes (hosted vs self-hosted), measured AI token usage, weekly subscription allowances (Claude & Gemini), fixed subscriptions, monthly budget, current month's spend, and projected month-end expenses.
  - **The CEO** — reviews the weekly Librarian, Researcher, and Accountant reports + hardcoded self-audit gaps, hard-capped in Python at **<=2 clarification retours**, drafts long-term structural solutions (not band-aids), and hands goals over to the Coordinator.
  - **The Coordinator** — interactive session with a compact `<=100`-line clock-stamped state file, task sizing (20%–40% context window target), collision checks, and weekly read-only Executive Briefs.
- **Vanilla Studio ("Home Page") + Visual Design Canvas + One-Command `vanilla go`**
  - `vanilla home` opens your creative terminal (keeping the background Coordinator free of brainstorming clutter & context rot) to walk through **Main Goal → Desired Functionalities → Feasibility Reconciliation (`vanilla studio blueprint`) → Interactive Mockups → Kanban Roadmap (`vanilla studio board`) → OpenSpec Handoff**.
  - **Optional local note writer (off by default)** — on a computer with its own graphics card, a model served by [Ollama](https://ollama.com) on that same computer can draft the OpenSpec hand-off note from the saved Studio chat. You read the draft and say yes before it reaches the Coordinator, the chat never leaves the computer, and if the model is not available Studio writes the note itself as usual. See [docs/dev/local-note-writer.md](docs/dev/local-note-writer.md).
  - **UI Design Inspiration (Max 3 Sites)** — `vanilla design inspire [topic]` recommends Dribbble plus at most 2 topic-matched picks so you never drown in tabs.
  - **Figma-Style Browser Mockups & `01/02/03` Animation Previews** — drop numbered images (`01.png`, `02.png`, `03.png`...) into a folder, describe the motion/effect, and run `vanilla design mockup ... --serve` to open a clickable local browser canvas where you take all the time you need to drag/resize blocks, sketch, drop numbered pins, preview animations, and click **"Save Feedback for Agent"**.
  - **One-Command Build Launch (`vanilla go [--autopilot]`)** — starts the factory from start until an executive decision is required (supervised default), or opt-in `--autopilot` (explicitly marked *not recommended*; Coordinator takes sensible non-destructive product & modern-UI decisions for Swiss-clock reliability, still never spending money or deleting data, and notifies you when done).
- **Token-Economical Dynamic Skill Switching & Marketplace Discovery** — treats your Claude & Gemini weekly allowance as a precious resource: `software-engineer` is always loaded as a tiny core skill, `vanilla skills route` activates only the 1–2 relevant skills on demand, and `vanilla skills search` discovers new skills across Anthropic's and Google's marketplaces.
- **20%–40% Context Auto-Management & Seamless Fresh-Window Rotation** — `vanilla context check` monitors load against the 20%–40% sweet spot; `vanilla context rotate` saves a `<=80`-line handoff capsule so `vanilla home --resume` opens a fresh low-context window seamlessly without losing state.
- **Hardware-Sized Local Docker GitHub Actions Runners + Event-Driven Agentic Auto-Throttle (`vanilla runners`)** — computes optimal runner count and CPU/RAM container caps right after hardware detection, checks for Docker (offering automatic Docker installation via `vanilla setup --apply` if missing), generates isolated `vanilla.managed=true` Docker Compose runners, and wires them into an event-driven feedback loop with the Resource Monitor: **0 AI tokens while your PC is calm**, **30-second sustained-load debounce** (`brake_sustained_sec=30s`) so brief CPU/GPU spikes never false-trigger (while known games, thermal emergencies & low RAM brake immediately), triggers a cheap **Claude Haiku** or **Gemini Flash-Lite** model on sustained high load to classify the workload and **`docker stop`** runners to free 100% RAM/CPU/GPU, and applies a smooth **gas pedal** (`recovery_stable_sec=90s`) back to **FULL SPEED** (`docker start` all runners, full CPUs, test workers & GPU Librarian) once your PC is free again.
- **Auto-Throttle, Gaming Mode & Task-Manager Diagnostics (`vanilla top` / `vanilla resources`)** — automatically slows down background build lanes or pauses lanes & GPU usage to a complete **standstill** the moment you launch a game, heavy GPU app, or run low on CPU/RAM/VRAM, then resumes smoothly when you're done; also inspects top processes and flags stuck/runaway CPU, RAM pressure, GPU overheating, and disk issues.
- **Mature-Project Ops & Hardware Upkeep Autopilot** — `vanilla ops status|setup` lets your agents wire up **Dependabot**, **CI/CD**, **Sentry** (crash radar), **Resend** (app email), and **Domain/DNS/HTTPS** while keeping billing and legal ownership safely in your hands; `vanilla maintain` checks disk, RAM, GPU, Docker leftovers, CLI health, and Librarian shelves in one command.
- **Plain-English Glossary (`vanilla explain`)** — explains scary terms (`terminal`, `git`, `github`, `pull request`, `ci/cd`, `sentry`, `resend`, `dns`, `mcp`, `openspec`, etc.) in plain English anytime.
- **Instant Claude ↔ Gemini Switching & Allowance Failover** — switch primary CLI or any lane anytime (`vanilla switch gemini` / `vanilla switch claude`), with optional automatic failover in build lanes when one provider runs out of allowance.
- **2-Phase, 14-Step Non-Skippable LangGraph Onboarding (Adaptive: `noob` | `normal` | `pro`)**
  - **Phase 1 (Steps 1–3, non-agentic questionnaire — zero AI needed):** asks your name/alias, a little about you, age, and dev experience (`noob` | `normal` | `pro` — switchable anytime via `vanilla level`), picks your primary AI (`claude` or `gemini`), and guides you through connecting Anthropic and/or Google credentials (including account creation, or continuing with just one and adding the second later via `vanilla auth`).
  - **Phase 2 (Steps 4–14, AI-superpowered conversational onboarding):** once connected, unlocks conversational `? <question>` help adapted to your level while discovering OS/hardware, installing reliable software (including OpenSpec), setting up GitHub/CI, lanes, budget/Accountant, 5-step weekly routine, and saving all config & Librarian indexes. Checkpointed in SQLite so no step is ever skipped.
- **Clock & Calculator MCP Tools** — gives the model exact host time (`clock_now`, `clock_diff`) and a safe AST deterministic calculator (`calculate`) so it never guesses durations, counts, percentages, or token math.
- **Built-in Honesty & Conciseness Posture** — every generated `CLAUDE.md` and `GEMINI.md` enforces:
  > *"Be very concise, be brutally honest, if you don't know an answer just say so."*
- **Dynamic Build Lanes** — add, remove, list, run, and watch parallel build lanes (`STOP-CHAIN`, `CHAIN-STOP:`, `HOLD`, retry & rate-limit backoff) across Linux, macOS, WSL, and Windows.
- **Out-of-the-Box Engineering Guardrails** — enforces **OpenSpec** (auto-installed if missing at discovery), stores the 212-page **`modern-web-guidance`** guide on an isolated **Librarian reference shelf** (`search_docs(..., shelf="web-guidance")` — pulled out only when needed so it never bloats context), enforces **moderate FP & pragmatic DDD**, and requires every PR to pass **Code Simplification → Code Review** before pushing or opening.
- **5-Step Weekly Routine (plain Python cron — acyclic & contained)** — (1) **Head Librarian** → (2) **Weekly Researcher** (CVEs/Dependabot, tech-stack updates, **AI model context-window check with 20%–40% lane sizing budgets**) → (3) **Weekly Accountant** (monthly budget, spend, Actions minutes, tokens & weekly allowances) → (4) **The CEO** (reviews all 3 reports + hardcoded self-audit gaps, hard-capped at **<=2 clarification retours**, drafts long-term structural strategy, hands over to Coordinator) → (5) **Read-Only Coordinator Site Check** (1-page Executive Brief & assembly-lane plan for your sign-off).
- **GPU Librarian with automatic keyword fallback** — the `librarian-mcp` companion project (BGE-M3 embeddings + `bge-reranker-v2-m3` on an NVIDIA or Apple Silicon GPU) answers the same `search_code`, `search_docs`, `find_symbol`, `related_files`, `file_outline` and `search_history` tools with a reranker. `vanilla tools librarian install` downloads it into `~/.vanilla`, writes its config for this computer and this project, and starts it; after that the desktop shortcut starts it in the background every time. On a computer whose hardware qualifies, `vanilla start` offers this once. If the Librarian is not running, or has not read the project yet, built-in keyword search answers instead with no error. `vanilla doctor` and `vanilla tools librarian` say which one is answering.
- **Weekly System Check (no AI, runs before the five steps)** — re-reads this computer's hardware (CPU, RAM, GPU, driver) and installed software (CLIs, Python packages), compares them with last week's snapshot, and flags stored settings that no longer match the machine (lanes, test workers, Librarian profile, local runner sizing). It installs and changes nothing: findings land in the weekly brief and the improvement list, one proposal per fix command, for the CEO, the Coordinator, and you to act on.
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

### One-step install on a new computer

Nothing installed yet? This checks for git, uv, Claude Code and GitHub's `gh`, shows what is missing, installs it after you say yes (each with its vendor's own installer), downloads Vanilla into `~/vanilla` and puts the shortcut on the Desktop.

macOS and Linux:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Cook1eMonster/vanilla/main/install.sh)
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/Cook1eMonster/vanilla/main/install.ps1 -OutFile install.ps1; powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Add `--check` (`-Check` on Windows) to only see what is installed and what is missing. After that, the Desktop shortcut keeps checking on every start, and offers to install anything Vanilla cannot work without.

### Desktop shortcut & updates

```bash
uv run vanilla shortcut     # once: puts a "Vanilla" shortcut on the Desktop
```

Double-clicking the shortcut opens a terminal and runs `vanilla start`, which:

1. **Looks for a newer Vanilla** on GitHub and lists what changed. Nothing is installed unless you type `update` — then it installs and restarts itself with the new version.
2. **Checks the tools it needs** (git, uv, an AI assistant) and **starts Docker** in the background if it is installed but not running.
3. **Runs first-time setup** if this computer has not been onboarded yet.
4. **Opens the cockpit** and leaves a prompt ready for `vanilla ...` commands.

If Vanilla cannot start, the shortcut's window stays open and says so. For whoever maintains Vanilla there is a developer mode (`vanilla shortcut --dev`, off by default): the shortcut then also offers to open Claude on Vanilla's own code, with a prompt that points it at `docs/dev/mac-first-run.md`.

You can also run `vanilla update` (or `vanilla update --check`) yourself at any time. An update only ever moves this copy forward to exactly what was published on `main`; a copy with hand-made changes, or on another branch, is left untouched and told why. Turn either behaviour off under `launcher:` in `~/.vanilla/config.yaml` (`check_updates`, `start_docker`).

### Non-interactive quick test

```bash
uv run vanilla onboard --yes --project /path/to/your/repo
uv run vanilla doctor
uv run vanilla status
```

---

## The 2-Phase, 14-Step LangGraph Onboarding Sequence

Vanilla uses a compiled LangGraph `StateGraph` with SQLite checkpointing (`~/.vanilla/onboarding.sqlite`). Every node enforces prerequisites so **no step can be skipped**; if you exit midway, running `vanilla onboard` again resumes cleanly.

**Phase 1 — Non-Agentic Questionnaire (zero AI required):**
1. **`profile_and_level`** — Name/alias, a little about you, age (optional), and experience level (`noob` | `normal` | `pro`, switchable anytime via `vanilla level`).
2. **`choose_primary_agent`** — Pick your primary AI (`claude` or `gemini`), whether to connect the second now or later, and auto-failover.
3. **`connect_credentials`** — Check/connect Anthropic and/or Google credentials (with account-creation steps; continue with just one and add the other later via `vanilla auth`). Unlocks AI superpowers!

**Phase 2 — AI-Superpowered Conversational Onboarding (level-adapted to `noob`/`normal`/`pro`; type `? <question>` anytime):**
4. **`welcome_and_overview`** — Concise tour of the four pillars + CEO + your first goals & approval boundaries.
5. **`discover_environment`** — Detects OS/WSL, shell, Python, `git`, `gh`, `docker`, `uv`, `node`, `openspec`, `claude`, and `gemini`.
6. **`discover_hardware`** — Measures CPU, GPUs/VRAM/driver, RAM, and disk, then runs a fast (<1s) **Swiss-clock Librarian feasibility benchmark** (FTS5 latency, GPU/CPU vector throughput, disk I/O) to pick the highest-excellence non-degrading Librarian profile (`hybrid-gpu-full` by default on verified GPUs, `hybrid-cpu-light` on fast CPUs, or `fts5-symbol-exact` when embeddings would hurt latency or quality).
7. **`provision_software`** — Plans reliable versions of missing software (including OpenSpec & selected AI CLIs) with explicit confirmation before installing.
8. **`discover_project`** — Inspects your first project and adapts behavior to its type (`greenfield`, `brownfield`, `growth`, `mature`, `maintenance`).
9. **`setup_github_and_cicd`** — Checks `gh auth status`, guides GitHub sign-in if needed, and offers a stack-matched `.github/workflows/ci.yml`.
10. **`configure_lanes`** — Reviews hardware-recommended lanes and lets you add or remove lanes interactively.
11. **`configure_budget_and_accounting`** — Sets currency, monthly budget, subscriptions, and Actions runner type with an immediate cost estimate.
12. **`configure_weekly_routine`** — Schedules the 5-step weekly chain (Librarian → Researcher → Accountant → CEO → Coordinator) + optional extra watch topics.
13. **`configure_tools_and_rules`** — Confirms Clock, Calculator, Researcher, Librarian mode, moderate FP/DDD, OpenSpec, PR simplify→review gate, and honesty rule.
14. **`review_and_apply`** — Summarizes every choice, saves `~/.vanilla/config.yaml`, generates `CLAUDE.md`, `GEMINI.md`, `ANTIGRAVITY.md`, MCP configs, hooks, queues & CI, and indexes Librarian + reference shelves (`web-guidance`).

---

## Core Commands

```bash
# Everyday Cockpit & Multi-Project Switching
vanilla dash
vanilla projects list
vanilla projects add /path/to/another-repo
vanilla projects use another-repo
vanilla projects info
vanilla projects remove another-repo

# Studio Home Page, Visual Design Canvas, Kanban Board & One-Command `vanilla go`
vanilla home [--topic "..."] [--resume] [--agent claude|gemini]
vanilla design inspire [dashboard|mobile|animation]
vanilla design mockup home-ui "Home Dashboard" --goal "Daily overview" --anim-dir ./frames --motion "Smooth slide" --serve
vanilla design feedback home-ui
vanilla studio blueprint --goal "..." --desired "Feature A" --desired "Feature B" --mvp "Feature A"
vanilla studio handoff my-feature "My Feature" --summary "..." --task "Task 1" --write-to-repo
vanilla studio board [--serve]
vanilla go [--dry-run] [--autopilot]
vanilla coordinator inbox [--status pending]
vanilla skills list
vanilla skills route "fix dialog popover css"
vanilla skills search "postgres migrations"
vanilla context check [--tokens 380000]
vanilla context rotate studio --goal "..." --next "..."

# Plain-English help, Secret & PII Leak Guard, hardware benchmark, Auto-Throttle (Gaming Mode), local Docker runners & ops autopilot
vanilla explain [term]
vanilla benchmark [--save] [--json]
vanilla top [--json]
vanilla resources status|diagnose|pause|resume
vanilla runners plan [--save] [--json]
vanilla runners route [--apply] [--reset-day 15] [--allow-overage]
vanilla runners generate
vanilla runners sync [--dry-run]
vanilla runners hourly [--skip-agent] [--dry-run]
vanilla runners schedule
vanilla runners watch [--every 15]
vanilla safety check [path] [--strict]
vanilla safety install-hook [path]
vanilla maintain [--apply]
vanilla ops status
vanilla ops setup dependabot --apply
vanilla ops setup ci --apply
vanilla ops setup sentry|resend|domain

# Delivery ground rules (protect the main branch, limit what agents can push)
vanilla delivery status
vanilla delivery setup [--apply]
vanilla delivery token
vanilla runners pin [--pull]

# Desktop shortcut, launcher & self-update
vanilla shortcut [--dev|--no-dev]
vanilla start [--no-update-check] [--no-docker]
vanilla update [--check]

# Onboarding, level switching, credentials, setup & health
vanilla onboard [--reset] [--yes] [--project PATH]
vanilla level noob|normal|pro
vanilla auth [claude|gemini] [--api-key KEY]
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
vanilla routine system-check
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
vanilla tools librarian [install|external|builtin|disabled]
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

See [ARCHITECTURE.md](ARCHITECTURE.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [ETHICS.md](ETHICS.md) (our **Do No Harm** commitment & accidental-leak safety guardrails). Licensed under [GNU AGPL-3.0](LICENSE) (contact the maintainer for commercial/dual-licensing inquiries).
