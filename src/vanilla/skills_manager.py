"""Dynamic Skill Router, Always-Loaded Core `software-engineer` Skill, and Official Marketplace Search.

Treats Claude & Gemini weekly allowance tokens as a precious resource:
  - Always loads ONE compact core skill (`software-engineer`).
  - Dynamically activates only the 1-2 task-relevant skills for the current job (never stuffing
    every skill into every prompt; large references like 212-page `modern-web-guidance` stay on
    their isolated Librarian shelf).
  - Searches Anthropic's Claude skill/plugin marketplace and Google's Gemini skill/extension
    ecosystems when new specialized capabilities are needed.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from vanilla.config import VanillaConfig
from vanilla.researcher import ResearchDomain, SearchProvider, run_research


@dataclass(frozen=True)
class SkillDefinition:
    name: str
    summary: str
    always_loaded: bool
    triggers: tuple[str, ...]
    token_budget_hint: str
    instructions: str


CORE_SKILLS: dict[str, SkillDefinition] = {
    "software-engineer": SkillDefinition(
        name="software-engineer",
        summary="Always-loaded core engineering posture: moderate FP, pragmatic DDD, OpenSpec, Clock/Calculator, token discipline.",
        always_loaded=True,
        triggers=(),
        token_budget_hint="~250 tokens (always active)",
        instructions=(
            "Core Software Engineer Skill (ALWAYS LOADED):\n"
            "- Pragmatic DDD: name modules after real domain concepts, thin routes/UI, one source of truth per rule.\n"
            "- Moderate FP: small pure functions for rules/calculations; fast deterministic tests; zero ceremony.\n"
            "- OpenSpec first: align changes with `openspec/specs/` and `openspec/changes/` before coding.\n"
            "- Token economy: weekly allowance is precious — read narrowly via Librarian, avoid dumping whole logs/files.\n"
            "- Measured, never estimated: use Clock & Calculator MCP tools; never guess."
        ),
    ),
    "product-designer": SkillDefinition(
        name="product-designer",
        summary="Explore raw user ideas, clarify UX/goals in plain language, and compile into OpenSpec proposals.",
        always_loaded=False,
        triggers=(
            "idea", "design", "ux", "mockup", "feature", "workflow", "brainstorm",
            "plan", "proposal", "openspec", "user flow", "screen", "wireframe",
        ),
        token_budget_hint="~180 tokens (Studio / exploration)",
        instructions=(
            "Product Designer & Spec Compiler:\n"
            "- Explore the user's idea in plain language (1 short question at a time with a recommendation).\n"
            "- Keep ruthless product focus: refuse complexity that does not save the user real time.\n"
            "- Compile agreed ideas into clean OpenSpec (`proposal.md` + atomic `tasks.md`) and hand off to Coordinator inbox."
        ),
    ),
    "modern-web-guidance": SkillDefinition(
        name="modern-web-guidance",
        summary="On-demand modern HTML/CSS/client-side JS best practices pulled from Librarian `shelf='web-guidance'`.",
        always_loaded=False,
        triggers=(
            "html", "css", "frontend", "react", "next.js", "tailwind", "dialog", "modal",
            "popover", "form", "dark mode", "table", "accessibility", "a11y", "animation", "ui",
        ),
        token_budget_hint="0 bulk tokens (24-line excerpts via Librarian shelf)",
        instructions=(
            "Modern Web Guidance (Librarian Shelf):\n"
            "- NEVER load the 212-page guide into context. Query `search_docs(query=..., shelf='web-guidance')` for exact excerpts only."
        ),
    ),
    "researcher": SkillDefinition(
        name="researcher",
        summary="Strategy-first external search (Google + dev forums/YouTube, PubMed/arXiv) bounded to 1-3 rounds.",
        always_loaded=False,
        triggers=(
            "research", "look up", "cve", "vulnerability", "pubmed", "arxiv", "benchmark",
            "compare", "latest version", "not sure", "unsure", "best practice", "paper",
        ),
        token_budget_hint="~120 tokens (delegates to MCP `research_topic`)",
        instructions=(
            "Researcher Skill:\n"
            "- Call `research_plan` / `research_topic` whenever unsure or exploring external libraries/science/CVEs.\n"
            "- Stay bounded (1-3 rounds) and cite URLs + gaps honestly."
        ),
    ),
    "pr-quality-gate": SkillDefinition(
        name="pr-quality-gate",
        summary="Mandatory pre-PR pass: Code Simplification (behavior identical) -> Code Review -> tests green.",
        always_loaded=False,
        triggers=(
            "pr", "pull request", "review", "simplify", "refactor", "merge", "diff", "push", "commit",
        ),
        token_budget_hint="~140 tokens (pre-PR only)",
        instructions=(
            "Mandatory PR Gate:\n"
            "1. Simplify the pending diff for clarity/maintainability while keeping behavior 100% identical.\n"
            "2. Review the pending diff for bugs, security flaws, FP/DDD & OpenSpec compliance; fix every validated finding."
        ),
    ),
    "production-ops": SkillDefinition(
        name="production-ops",
        summary="Mature-project plumbing: Dependabot, CI/CD, Sentry crash radar, Resend email, Domains/DNS/HTTPS.",
        always_loaded=False,
        triggers=(
            "sentry", "resend", "dependabot", "domain", "dns", "https", "ssl", "deploy",
            "production", "backup", "ci/cd", "github actions", "secret", "email",
        ),
        token_budget_hint="~150 tokens (ops tasks only)",
        instructions=(
            "Production Ops Skill:\n"
            "- Use `ops_status` and `ops_setup` MCP tools to wire CI/Dependabot/Sentry/Resend/DNS cleanly.\n"
            "- Keep billing, domain ownership, and raw secrets strictly in the owner's hands."
        ),
    ),
    "accountant": SkillDefinition(
        name="accountant",
        summary="Monthly budget, fixed subscriptions, GitHub Actions minutes, token usage & weekly allowances.",
        always_loaded=False,
        triggers=(
            "budget", "cost", "expense", "subscription", "allowance", "billing", "minutes", "spend", "price",
        ),
        token_budget_hint="~100 tokens (budget/cost queries)",
        instructions=(
            "Accountant Skill:\n"
            "- Use `accounting_report`, `accounting_log_expense`, and `accounting_log_allowance`.\n"
            "- Report exact measured figures and label projections clearly."
        ),
    ),
}


def route_skills_for_task(task_text: str, *, max_dynamic: int = 2) -> list[SkillDefinition]:
    """Select the always-loaded `software-engineer` skill plus at most `max_dynamic` relevant skills."""
    low = (task_text or "").lower()
    selected: list[SkillDefinition] = [CORE_SKILLS["software-engineer"]]

    scored: list[tuple[int, SkillDefinition]] = []
    for skill in CORE_SKILLS.values():
        if skill.always_loaded:
            continue
        hits = sum(1 for kw in skill.triggers if kw in low)
        if hits > 0:
            scored.append((hits, skill))

    scored.sort(key=lambda pair: (-pair[0], pair[1].name))
    for _score, skill in scored[:max_dynamic]:
        selected.append(skill)
    return selected


def render_active_skills_block(skills: list[SkillDefinition]) -> str:
    """Compact prompt block for only the active skills (maximizing weekly token economy)."""
    lines = ["## Active Skills (Token-Economical Set)"]
    for sk in skills:
        tag = "ALWAYS" if sk.always_loaded else "DYNAMIC"
        lines.append(f"### [{tag}] `{sk.name}` ({sk.token_budget_hint})")
        lines.append(sk.instructions)
    return "\n".join(lines) + "\n"


def search_skill_marketplaces(
    query: str,
    *,
    cfg: VanillaConfig | None = None,
    providers: dict[str, SearchProvider] | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Search Anthropic's Claude skill/plugin marketplace and Google's Gemini skill/extension catalogs."""
    clean = query.strip()
    anthropic_topic = f"{clean} site:github.com/anthropics OR site:claude.com claude code plugin skill"
    google_topic = f"{clean} site:github.com/google-gemini OR site:github.com/GoogleChrome gemini cli skill extension"

    ant_res = run_research(
        anthropic_topic,
        cfg=cfg,
        domain=ResearchDomain.SOFTWARE,
        goal_context="Find official or high-trust Claude Code skills/plugins on Anthropic's marketplace",
        max_rounds=1,
        max_results=5,
        providers=providers,
        home=home,
    )
    goo_res = run_research(
        google_topic,
        cfg=cfg,
        domain=ResearchDomain.SOFTWARE,
        goal_context="Find official or high-trust Gemini CLI skills/extensions on Google's marketplace",
        max_rounds=1,
        max_results=5,
        providers=providers,
        home=home,
    )
    return {
        "query": clean,
        "anthropic_marketplace": ant_res.get("kept_hits") or [],
        "google_marketplace": goo_res.get("kept_hits") or [],
        "anthropic_brief": ant_res.get("saved_path", ""),
        "google_brief": goo_res.get("saved_path", ""),
    }


def list_builtin_skills() -> list[dict[str, Any]]:
    return [asdict(sk) for sk in CORE_SKILLS.values()]
