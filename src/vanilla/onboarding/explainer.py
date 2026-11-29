"""Plain-language explanations and optional Claude/Gemini Q&A during onboarding."""

from __future__ import annotations

from pathlib import Path

from vanilla.agents.registry import ask_llm
from vanilla.config import DEFAULT_CORE_INSTRUCTION, AgentName

STEP_EXPLANATIONS: dict[str, str] = {
    "welcome_and_overview": (
        "Welcome to Vanilla — your personal AI factory harness for Claude Code and Gemini CLI.\n\n"
        "Here is how the three pillars of your factory fit together:\n"
        "  1. The Coordinator: one interactive session you talk to. It watches progress, sizes tasks,\n"
        "     checks for file collisions, and queues work (memory kept in a <=100-line state file).\n"
        "  2. The Librarian: a local denoising search index that narrows big repos to 3-5 files so\n"
        "     models neither drown in grep noise nor edit blind from tiny snippets.\n"
        "  3. The Researcher: employed whenever you ask, when an agent is unsure, or when external\n"
        "     evidence aligns better with your goals. Plans a search strategy first, queries Google +\n"
        "     domain portals (dev forums/YouTube for code, PubMed/arXiv for science), eyeballs hits,\n"
        "     retries if weak without going too far, and returns a concise cited brief.\n\n"
        "Around those three pillars:\n"
        "  • Switchable Build Lanes (Claude Code <-> Gemini CLI): parallel capacity slots you can add,\n"
        "    remove, or switch between Claude and Gemini anytime — with optional auto-failover if one\n"
        "    provider runs out of allowance.\n"
        "  • Weekly Routine: Head Librarian (written-knowledge housekeeping, never edits code) and\n"
        "    read-only Coordinator Site Check (1-page Executive Brief + next week's plan).\n"
        "  • Clock & Calculator MCP tools + Light Metrics & Observer that proposes improvements.\n\n"
        "This onboarding runs on a strict 10-step LangGraph state machine: no step can be skipped,\n"
        "and if you quit midway, running `vanilla onboard` again resumes where you left off."
    ),
    "discover_environment": (
        "Step 2/10 — Environment Discovery.\n"
        "Vanilla inspects your OS, shell, Python runtime, Git/GitHub CLI, Docker, and which AI\n"
        "terminal CLIs (`claude`, `gemini`) are installed. Everything is read-only."
    ),
    "discover_hardware": (
        "Step 3/10 — Full Hardware Discovery.\n"
        "Vanilla measures your CPU model & cores, GPU(s) & VRAM, total/free RAM, and free disk.\n"
        "From those real numbers, it calculates safe lane parallelism, per-lane test workers,\n"
        "and which software tier fits this machine."
    ),
    "discover_objectives": (
        "Step 4/10 — Objectives & Agent Preferences.\n"
        "Tell Vanilla who you are, which terminal AI CLI(s) you want to use (Claude, Gemini, or both),\n"
        "your main goals, and what always requires your explicit approval."
    ),
    "provision_software": (
        "Step 5/10 — Hardware-Matched Software Provisioning.\n"
        "Based on your OS, package manager, CPU, GPU/CUDA driver, RAM, and chosen AI CLIs, Vanilla\n"
        "plans the most reliable versions of any missing tools (Node LTS, Git, gh, uv, Claude Code,\n"
        "Gemini CLI, and optional GPU embeddings only on capable GPUs). You review and approve before\n"
        "anything is installed."
    ),
    "discover_project": (
        "Step 6/10 — First Project & Project Type.\n"
        "Vanilla inspects your target project and adapts its behavior to the project type:\n"
        "  • greenfield  — small/new: direct file reads, fast iteration\n"
        "  • brownfield  — existing repo with hidden coupling: Librarian Zoom-In + caller/history checks\n"
        "  • growth      — large & fast-moving: denoising search + lane collision checks\n"
        "  • mature      — production code: tight excerpts, strict caller & history safeguards\n"
        "  • maintenance — bugfix/upkeep: minimal diffs, reproduction test first"
    ),
    "configure_lanes": (
        "Step 7/10 — Build Lanes.\n"
        "Lanes are capacity slots named by weight (e.g. primary, secondary, accessory) or custom roles.\n"
        "Each lane has a folder, a queue file, and a default agent/model. You can accept the\n"
        "hardware-recommended lanes or add/remove lanes right now (and anytime later via `vanilla lanes`)."
    ),
    "configure_weekly_routine": (
        "Step 8/10 — Weekly Routine (Head Librarian & Coordinator Site Check).\n"
        "Agree on when the weekly routine runs:\n"
        "  • Head Librarian: keeps docs/maps accurate, runs health X-ray, never edits app code.\n"
        "  • Site Check: strictly read-only audit producing a 1-page Executive Brief and next week's plan."
    ),
    "configure_tools_and_rules": (
        "Step 9/10 — Clock, Calculator, Researcher, Honesty Rule & Light Metrics.\n"
        "Vanilla gives your AI CLI a deterministic Clock, Calculator, and Researcher via MCP, gathers light\n"
        "metrics to propose workflow improvements over time, and bakes this core instruction into\n"
        "CLAUDE.md and GEMINI.md:\n"
        f'  "{DEFAULT_CORE_INSTRUCTION}"'
    ),
    "review_and_apply": (
        "Step 10/10 — Review & Apply.\n"
        "Review every agreed setting before Vanilla writes your config, generated CLAUDE.md/GEMINI.md\n"
        "instructions, MCP snippets, clock hooks, and queue templates."
    ),
}


def answer_onboarding_question(
    step_name: str,
    question: str,
    *,
    preferred_agent: AgentName = AgentName.CLAUDE,
    allow_llm: bool = True,
    cwd: Path | None = None,
) -> str:
    """Answer a user's question during onboarding concisely and honestly."""
    context = STEP_EXPLANATIONS.get(step_name, "")
    prompt = (
        f"{DEFAULT_CORE_INSTRUCTION}\n"
        "You are guiding a user through Vanilla (an AI factory harness for Claude Code and Gemini CLI).\n"
        f"Current onboarding step: {step_name}\n"
        f"Step context:\n{context}\n\n"
        f"User question: {question}\n"
        "Answer in at most 5 plain-language sentences."
    )
    if allow_llm:
        ans, source = ask_llm(prompt, preferred_agent=preferred_agent, cwd=cwd)
        if ans:
            return f"[{source}] {ans}"
    return (
        "No live AI CLI/API is reachable right now to answer free-form questions. "
        f"Here is the built-in guide for `{step_name}`:\n{context}"
    )
