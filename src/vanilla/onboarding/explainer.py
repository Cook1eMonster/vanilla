"""Plain-language explanations, concept glossary, and optional Claude/Gemini Q&A during onboarding."""

from __future__ import annotations

from pathlib import Path

from vanilla.agents.registry import ask_llm
from vanilla.config import DEFAULT_CORE_INSTRUCTION, AgentName

CONCEPT_GLOSSARY: dict[str, str] = {
    "github": (
        "GitHub is an online home for your code (like cloud storage with full history and safety gates). "
        "Every change can be reviewed in a Pull Request before joining your main project."
    ),
    "ci/cd": (
        "CI/CD (Continuous Integration / Continuous Delivery) is an automatic safety inspector that runs "
        "your tests and linters on every Pull Request so broken code cannot quietly slip in."
    ),
    "ci": (
        "CI (Continuous Integration) automatically runs tests and checks every time code is pushed or "
        "a Pull Request is opened."
    ),
    "context window": (
        "An AI model's short-term working memory, measured in tokens. Keeping each lane job between "
        "20% and 40% of the window gives the model room to think clearly without forgetting earlier rules."
    ),
    "lane": (
        "A build lane is an assembly slot that works through one queue of tasks, opening one fresh AI "
        "session per task so context never gets cluttered."
    ),
    "mcp": (
        "MCP (Model Context Protocol) is a standard plug-in cable that gives Claude Code and Gemini CLI "
        "exact tools like Vanilla's Clock, Calculator, Librarian, Researcher, and Accountant."
    ),
    "allowance": (
        "Subscription plans (Claude Pro/Max, Gemini AI plans) give a flat monthly price with rolling "
        "weekly/daily usage caps. Vanilla lets you switch between Claude and Gemini when one hits its cap."
    ),
    "fp": (
        "Moderate FP (Functional Programming) means writing small pure functions for rules and calculations "
        "(same inputs always give the same output, no hidden state), making tests fast and reliable."
    ),
    "ddd": (
        "Pragmatic DDD (Domain-Driven Design) means naming folders and modules after real concepts in "
        "your project rather than generic technical buckets, keeping one source of truth per rule."
    ),
    "dependabot": (
        "Dependabot watches your project's libraries for newly discovered security vulnerabilities and "
        "flags updates. Vanilla's Weekly Researcher combines Dependabot alerts with live CVE checks."
    ),
    "openspec": (
        "OpenSpec keeps plain-English specifications (`openspec/specs/`) and change proposals "
        "(`openspec/changes/`) alongside your code so every feature is agreed and validated before coding."
    ),
}

STEP_EXPLANATIONS: dict[str, str] = {
    "welcome_and_overview": (
        "Welcome to Vanilla — your personal AI factory harness for Claude Code and Gemini CLI.\n\n"
        "Here are the FOUR pillars of your factory:\n"
        "  1. The Librarian: internal codebase search index that narrows big repos to 3-5 files.\n"
        "  2. The Researcher: external web/portal search (Google + dev forums/YouTube, PubMed/arXiv)\n"
        "     employed whenever you ask, when an agent is unsure, or for weekly CVEs/stack/context checks.\n"
        "  3. The Accountant: tracks subscriptions, weekly allowances, GitHub Actions minutes, AI token\n"
        "     usage, monthly budget, current spend, and projected month-end expenses.\n"
        "  4. The Coordinator: interactive director of operations with a <=100-line state file that\n"
        "     carves assembly-lane jobs into the 20%-40% context sweet spot.\n\n"
        "Around them: switchable Claude <-> Gemini build lanes (with auto-failover), Clock & Calculator\n"
        "MCP tools, moderate FP/DDD rules, and a light metrics observer that proposes improvements.\n\n"
        "This onboarding runs on a strict 12-step LangGraph state machine so no step is skipped.\n"
        "Tip: at any prompt, type `? <concept or question>` (e.g. `? what is ci/cd`) for a plain explanation."
    ),
    "discover_environment": (
        "Step 2/12 — Environment Discovery.\n"
        "Vanilla inspects your OS, shell, Python runtime, Git/GitHub CLI, Docker, and which AI\n"
        "terminal CLIs (`claude`, `gemini`) are installed. Everything is read-only."
    ),
    "discover_hardware": (
        "Step 3/12 — Full Hardware Discovery.\n"
        "Vanilla measures your CPU model & cores, GPU(s) & VRAM, total/free RAM, and free disk.\n"
        "From those real numbers, it calculates safe lane parallelism, per-lane test workers,\n"
        "and which software tier fits this machine."
    ),
    "discover_objectives": (
        "Step 4/12 — Objectives & Agent Preferences.\n"
        "Tell Vanilla who you are, which terminal AI CLI(s) you want to use (Claude, Gemini, or both),\n"
        "whether lanes should auto-failover on allowance limits, your goals, and approval boundaries."
    ),
    "provision_software": (
        "Step 5/12 — Hardware-Matched Software Provisioning.\n"
        "Based on your OS, package manager, CPU, GPU/CUDA driver, RAM, and chosen AI CLIs, Vanilla\n"
        "plans the most reliable versions of any missing tools (Node LTS, Git, gh, uv, Claude Code,\n"
        "Gemini CLI, and optional GPU embeddings only on capable GPUs). You approve before installing."
    ),
    "discover_project": (
        "Step 6/12 — First Project & Project Type.\n"
        "Vanilla inspects your target project and adapts its behavior to the project type:\n"
        "  • greenfield  — small/new: direct file reads, fast iteration\n"
        "  • brownfield  — existing repo with hidden coupling: Librarian Zoom-In + caller/history checks\n"
        "  • growth      — large & fast-moving: denoising search + lane collision checks\n"
        "  • mature      — production code: tight excerpts, strict caller & history safeguards\n"
        "  • maintenance — bugfix/upkeep: minimal diffs, reproduction test first"
    ),
    "setup_github_and_cicd": (
        "Step 7/12 — GitHub Account & CI/CD Pipeline Setup.\n"
        "GitHub stores your code history safely in the cloud, and a CI/CD pipeline automatically runs\n"
        "tests & checks on every Pull Request before anything merges. Vanilla checks if `gh` is signed\n"
        "in (guiding account/login setup if not) and can generate a starter `.github/workflows/ci.yml`."
    ),
    "configure_lanes": (
        "Step 8/12 — Build Lanes.\n"
        "Lanes are parallel capacity slots (e.g. primary, secondary, accessory) that build one item per\n"
        "fresh session targeting 20%-40% of the model's context window. Add or remove lanes right here."
    ),
    "configure_budget_and_accounting": (
        "Step 9/12 — Cost Estimation, Monthly Budget & The Accountant.\n"
        "Subscriptions (like Claude or Gemini plans) cost a fixed monthly fee with weekly allowance caps,\n"
        "while API usage or hosted GitHub Actions overages vary by volume (self-hosted runners are $0/min).\n"
        "Set your monthly budget and subscriptions so the Accountant can estimate and track spend."
    ),
    "configure_weekly_routine": (
        "Step 10/12 — 4-Step Weekly Routine.\n"
        "Agree on the schedule for the weekly automated chain:\n"
        "  1. Head Librarian — written-knowledge housekeeping & health X-ray (never edits app code)\n"
        "  2. Weekly Researcher — vulnerabilities (Dependabot-style), tech-stack updates & model context windows\n"
        "  3. Weekly Accountant — monthly budget vs spend, Actions minutes, token usage & weekly allowances\n"
        "  4. Coordinator Site Check — strictly read-only 1-page Executive Brief & next week's plan"
    ),
    "configure_tools_and_rules": (
        "Step 11/12 — Clock, Calculator, Researcher, Moderate FP/DDD & Honesty Rule.\n"
        "Vanilla gives your AI CLI exact Clock, Calculator, Researcher, and Accountant MCP tools,\n"
        "enforces moderate FP & pragmatic DDD, gathers light metrics, and bakes in:\n"
        f'  "{DEFAULT_CORE_INSTRUCTION}"'
    ),
    "review_and_apply": (
        "Step 12/12 — Review & Apply.\n"
        "Review every agreed setting before Vanilla writes your config, generated CLAUDE.md/GEMINI.md\n"
        "instructions, MCP snippets, clock hooks, queue templates, and starter CI/CD workflow."
    ),
}


def lookup_concept(question: str) -> str | None:
    low = question.lower()
    for term, explanation in CONCEPT_GLOSSARY.items():
        if term in low:
            return f"[{term}] {explanation}"
    return None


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
    glossary_hit = lookup_concept(question)
    prompt = (
        f"{DEFAULT_CORE_INSTRUCTION}\n"
        "You are guiding a user (who may be unfamiliar with developer terms) through Vanilla, "
        "an AI factory harness for Claude Code and Gemini CLI.\n"
        f"Current onboarding step: {step_name}\n"
        f"Step context:\n{context}\n\n"
        f"User question: {question}\n"
        "Explain in plain, friendly language in at most 5 sentences."
    )
    if allow_llm:
        ans, source = ask_llm(prompt, preferred_agent=preferred_agent, cwd=cwd)
        if ans:
            return f"[{source}] {ans}"
    if glossary_hit:
        return glossary_hit
    return (
        "No live AI CLI/API is reachable right now to answer free-form questions. "
        f"Here is the built-in guide for `{step_name}`:\n{context}"
    )
