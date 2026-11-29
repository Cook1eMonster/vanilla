# Weekly Coordinator Site Check Playbook (Read-Only)

Read-only weekly operations audit producing a single one-page Executive Brief for the owner. Works with either Claude Code or Gemini CLI.

## Hard Boundary

This session is **strictly read-only**:
- Never edit code, specs, docs, or build-queue files.
- Never merge, close, or comment on pull requests, and never push.
- Never delete files, prune Docker, or start/stop lanes.
- Write **only** `executive-brief.md` in the weekly report folder.

## Inputs

Trust `site-facts.md` (gathered deterministically by `vanilla routine site-check`) and `weekly-research.md` (gathered by Step 2: Dependabot-style vulnerabilities, tech-stack updates, and verified AI model context windows with **20%–40% target token budgets**) for workstation vitals, lane status, light metrics, model/effort retry tables, and Workflow Observer proposals. Use `calculate` for any arithmetic. Check upcoming plans against **moderate FP & pragmatic DDD** principles.

## Deliverable (`executive-brief.md`)

One page, plain language, three sections only:
1. **Job-Site Vitals** — disk/RAM/Docker, lanes, weekly throughput, context fill, model retry table, top observer proposals.
2. **Proposed Next-Week Plan** — ordered items per lane, suggested model/effort changes backed by metrics, collision check.
3. **Executive Decisions** — 3 to 5 one-word (Yes/No or A/B) decisions with a one-sentence recommendation each.
