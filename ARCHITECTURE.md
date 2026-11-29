# Vanilla Architecture

Vanilla is organized into small, focused Python modules with zero hardcoded machine paths or personal data. All user state lives under `$VANILLA_HOME` (default `~/.vanilla`).

## Module Map

```text
src/vanilla/
├── config.py             Pydantic schema, YAML load/save, and 5 project-type behavior presets
├── discovery.py          Read-only OS/CLI environment probe, full CPU/GPU/RAM/Disk discovery, repo maturity scanner
├── benchmark.py          Fast (<1s) Swiss-clock Librarian feasibility benchmark (FTS5, GPU/CPU vector scoring, disk I/O -> optimal non-degrading profile)
├── resource_monitor.py   Built-in Task Manager, GPU/CPU/RAM Auto-Throttle (Gaming Mode standstill), and runaway-process/thermal diagnostics
├── local_runners.py      Hardware-sized local Docker GitHub Actions runners (`vanilla.managed=true`) wired into the Resource Monitor auto-throttle feedback loop
├── installer.py          Hardware-tiered software provisioner (OS pkg mgr, Docker install, CUDA wheel matching, pinned reliable specs, MCP merge)
├── agents/
│   ├── base.py           AgentBackend protocol, RunMode (headless/interactive/read_only), CHAIN-STOP & rate-limit detection
│   ├── claude.py         Claude Code CLI adapter (auto/dontAsk/remote-control/MCP flags)
│   ├── gemini.py         Gemini CLI adapter (-p/--yolo/-i/MCP snippets)
│   └── registry.py       Backend lookup, CLI detection, optional CLI/API Q&A helper
├── tools/
│   ├── clock.py          Exact host wall clock, ISO duration diff, bash/PowerShell prompt hooks
│   ├── calculator.py     Safe AST math/stats evaluator (no eval, bounded exponents)
│   ├── librarian.py      Zero-GPU SQLite FTS5 + regex symbol outline + git co-change index + isolated reference shelves (`web-guidance`)
│   └── external_librarian.py  Bridge to the GPU Librarian (`librarian-mcp`: BGE-M3 embeddings + reranker over HTTP MCP); returns None whenever the server is down or does not index the project, so the built-in index answers
├── mcp_server.py         FastMCP server (stdio & streamable-http) exposing Clock, Calculator, Librarian/Shelves, Researcher, Accountant, Metrics & Improvements
├── researcher.py         Plain-Python strategy-first Researcher (Google default + PubMed/arXiv/GitHub/StackOverflow/YouTube, bounded 1-3 rounds)
├── accountant.py         Monthly budget, subscriptions, GitHub Actions minutes, token costs, weekly allowances & end-of-month projection
├── governance.py         Hardcoded self-audit gap detectors, read-only CEO review (hard-capped at <=2 retours), Coordinator handover & containment caps
├── ops.py                Mature-project autopilot (Dependabot, CI, Sentry, Resend, Domain/HTTPS guides) and hardware/software `vanilla maintain` checks
├── skills_manager.py     Always-loaded `software-engineer` core skill, dynamic 1-2 skill router, and Anthropic/Google marketplace discovery
├── context_manager.py    20%-40% context sweet-spot evaluator and <=80-line clock-stamped handoff capsules for seamless window rotation
├── studio.py             Vanilla Studio Home Page terminal, OpenSpec proposal/tasks compiler, and background Coordinator inbox
├── local_writer.py       A model on this computer (Ollama, qwen2.5-coder:7b) drafts Studio's hand-off note from the saved chat in passes of at most 40% of its window; on by default where it fits, installed only on a yes, this-computer-only, falls back to the Studio agent
├── design_canvas.py      <=3 UI inspiration sites, 01/02/03 animation loader, Figma-style local HTTP mockup canvas & Kanban board HTML
├── factory_runner.py     Goal->MVP blueprint reconciliation and one-command `vanilla go [--autopilot]` factory launcher with completion report & chime
├── safety.py             Do-No-Harm policy rules, offline secret/PII leak scanner (`vanilla safety check` + automatic pre-flight guard in `vanilla go`), owner-gated path matching, and the lane pre-push guard
├── delivery.py           Delivery ground rules: default-branch ruleset (no force push / deletion), lane push-guard install, and the `vanilla delivery status|setup|token` readiness checklist
├── credentials.py        Non-agentic Anthropic & Google auth detection, account guides, chmod-600 `~/.vanilla/.env` storage, and the scoped GitHub token injected into agent runs
├── onboarding/
│   ├── state.py          OnboardingState TypedDict & strict prerequisite invariant guards (2 phases, 14 ordered steps)
│   ├── explainer.py      Level-adapted step blurbs (`noob`|`normal`|`pro`), plain-English glossary & Phase 2 AI Q&A
│   └── graph.py          Compiled 14-node 2-phase LangGraph StateGraph with SqliteSaver checkpointing
├── lanes.py              Queue parser, cross-platform unattended lane runner (with Claude<->Gemini failover), and read-only lane watcher
├── coordinator.py        Interactive Coordinator launcher and <=100-line clock-stamped state file validator
├── routines.py           5-step weekly routine (Head Librarian -> Researcher -> Accountant -> CEO -> Site Check) & cron/systemd/Task Scheduler generators
├── messages.py           Tagged messages between code and agents: `tagged()` wraps prompt data so it cannot pass as instructions; `extract_blocks()` reads agent replies strictly (`<chain_stop>`, `<clarify_*>`, `<strategy>`)
├── managed_librarian.py  The GPU Librarian that Vanilla installs and starts itself: clone + `uv sync` into Vanilla's home, per-machine `repos.yaml` generated from Vanilla's config, background server start, first index
├── updater.py            Self-update: compares this checkout with `origin/main`, lists what is new, and moves forward by fast-forward only (never when the copy has local changes, its own commits, or sits on another branch)
├── launcher.py           What the desktop shortcut runs (`vanilla start`): core-tool checks with an offer to install what is missing, starting Docker in the background, and writing the Desktop shortcut for macOS, Windows and Linux. (`install.sh` / `install.ps1` in the repository root do the same checks before Vanilla exists on a computer.)
├── system_check.py       Weekly pre-flight (no AI): re-reads hardware & installed software, diffs against last week's snapshot, flags stored settings that no longer match the machine, files grouped proposals
├── metrics.py            Light SQLite metrics store (runs + tool calls) and deduplicated Claude `.jsonl` session parser
├── observer.py           Evidence-based Workflow Observer (20-40% context band) and unified Improvement Ledger (user requests + proposals)
├── templates.py          Generates CLAUDE.md, GEMINI.md, MCP snippets, clock hooks, queue templates, portable skills, and starter GitHub Actions CI
└── cli.py                Typer + Rich terminal entrypoint (`vanilla`)
```

## Runtime State Layout (`~/.vanilla/`)

- `config.yaml` — Agreed configuration from onboarding (editable anytime via `vanilla lanes`, `vanilla switch`, `vanilla account`, etc.).
- `onboarding.sqlite` — LangGraph `SqliteSaver` checkpoints enabling exact resume if onboarding is interrupted.
- `metrics.sqlite` — Light numbers-only telemetry (run durations, retries, context fill, tool call counts/latency). Never stores source code or personal data.
- `accounting.sqlite` — Monthly expenses, weekly subscription allowance readings, and GitHub Actions minute snapshots.
- `improvements.sqlite` — Unified backlog of user improvement requests (`source=user`) and observer/self-audit proposals (`source=observer`).
- `managed-librarian/` — The managed GPU Librarian: its checkout (`librarian-mcp/`), generated `repos.yaml`, index data, and `server.log`. Present only after `vanilla tools librarian install`.
- `coordinator-inbox/` — OpenSpec hand-off tickets from Studio (`<id>.json` plus `<id>/proposal.md` and `tasks.md`). `drafts/` inside it holds notes drafted by the local note writer that the person has not agreed to yet; the Coordinator's inbox listing never shows them.
- `studio-session.json` — Which Claude Code session the open Studio window is, written only when the local note writer is ready.
- `system-snapshot.json` — Last weekly system check's hardware & software facts (model names and version numbers only; no hostname, user name or paths), plus the snapshot it was compared against.
- `librarian/<project>.sqlite` — Incremental FTS5 + symbol + git-history index for the project.
- `librarian/shelf-<name>.sqlite` — Isolated `mature`-posture reference shelves (e.g. 212-page `web-guidance`), queried on demand without bloating context.
- `research/` — Dated concise research briefs saved by the Researcher.
- `generated/` — Generated `CLAUDE.md`, `GEMINI.md`, MCP snippets, portable skills, queue templates, and starter `ci/ci.yml`.
- `hooks/` — Cross-platform prompt clock hooks (`local-clock.sh`, `local-clock.ps1`).
- `reports/` — Dated weekly System Check, Head Librarian, Researcher, Accountant, CEO Strategy, Coordinator Handover, and Executive Briefs.
- `logs/lanes/` — Per-attempt lane logs and `gave-up-<lane>.txt` markers.

## Core Design Invariants

1. **No onboarding step can be skipped.** Every LangGraph node verifies all earlier steps are recorded in `completed_steps`, and `validate_all_steps_completed` verifies all 14 steps finished (Phase 1 Steps 1–3 strictly non-agentic; Phase 2 Steps 4–14 AI-superpowered).
2. **Measured, never estimated.** Time comes from the host clock; arithmetic comes from the AST calculator; session token usage deduplicates streaming request IDs so numbers are never inflated.
3. **Read-only means enforced.** Weekly Site Checks run deterministic read-only collectors first and constrain the agent's write permissions to a single brief file.
4. **Zero-GPU default, GPU optional.** Any developer can run `uv sync && uv run vanilla onboard` without installing PyTorch/CUDA. With `librarian_mode: external`, Vanilla's own Librarian tools forward to a running `librarian-mcp` server and fall back to the built-in keyword index whenever that server is not running or does not index the project. The agent sees one set of tools either way, and the built-in index is kept fresh in both modes. `vanilla tools librarian install` makes Vanilla manage that server itself: it clones `librarian-mcp` (the sibling of the repository Vanilla was cloned from; no address is hardcoded) into `~/.vanilla/managed-librarian/`, generates a `repos.yaml` describing only this computer and this project, starts the server in the background, and addresses the project by its collection name. Nothing is downloaded without the person's yes.
5. **Containment against runaway or hallucinated agent loops.**
   - **Code-enforced caps**: `MAX_CEO_RETOURS = 2`, `MAX_GAPS_PER_REPORT = 5`, `MAX_CEO_INITIATIVES = 5`, `max_rounds <= 3` in Researcher.
   - **Acyclic DAG**: `Librarian -> Researcher -> Accountant -> CEO (<=2 bounded retours) -> Coordinator -> Human`. No open agent-to-agent chatrooms.
   - **Evidence-first & dual-fix rule**: Deterministic collectors gather facts before any model speaks; every self-audit gap requires evidence, an immediate fix, and a structural prevention.
   - **Immutable harness & human circuit breaker**: Weekly agents cannot edit `src/vanilla/`, cannot push/merge code, and cannot modify build queues without explicit owner approval.
6. **Owner-gated paths are enforced in code, not only in prompts.** After every lane item, Python compares what the agent changed against `project.owner_gated_paths` (default: `.github/workflows/**`, `infra/**`, `deploy/**`) and pauses the lane on a match. A `pre-push` guard, active only while `VANILLA_LANE` is set, refuses lane pushes to the default branch or of gated files. Both catch agent mistakes; the hard boundary is the GitHub ruleset from `vanilla delivery setup --apply` and the scoped agent token. See [docs/design/agent-managed-cicd.md](docs/design/agent-managed-cicd.md).
7. **Each message has the form that suits its reader.**
   - **Code → agent:** data pasted into a prompt (weekly reports, a queue item's task) is wrapped in a named tag and declared to be data, so text inside it cannot pass as instructions or close its own block.
   - **Agent → code:** a reply the harness acts on is a named tag — `<chain_stop>question</chain_stop>` to pause a lane, `<clarify_librarian>…</clarify_librarian>` for a CEO question, `<strategy>…</strategy>` for the CEO's answer. It is validated (known role, non-empty, bounded length) and fails safe: an empty or cut-off `<chain_stop>` still pauses the lane. The older `CHAIN-STOP:` and `CLARIFY[role]:` lines are still understood.
   - **Code → code:** each weekly role's findings are written beside its report as `gaps-<role>.json`, and the CEO step reads that. The Markdown conclusion is for people and is parsed only when no data file exists.
   - **Anything a person reads stays Markdown.** OpenSpec proposals and task lists stay OpenSpec Markdown.
   - **Code → local model:** the local note writer (on by default where the computer has room) gets the Studio chat inside a tag it cannot close, in passes that each fill at most the 40% mark of its window, carrying only the note so far from one pass to the next. Its reply is JSON held to a schema and then checked again in Python. A reply that breaks a limit is refused, never trimmed, and the Studio agent writes the note instead. The chat is only ever sent to this computer, and Ollama and the model are installed only after the person's yes. See [docs/dev/local-note-writer.md](docs/dev/local-note-writer.md).
