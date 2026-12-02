"""Generate agent instructions (CLAUDE.md / GEMINI.md), MCP configs, hooks, and queue templates."""

from __future__ import annotations

import json
import platform
import shutil
import sys
from pathlib import Path

from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, ExperienceLevel, LaneConfig, VanillaConfig, vanilla_home
from vanilla.safety import DO_NO_HARM_RULES, render_git_safety_hook
from vanilla.tools.clock import render_clock_hook_bash, render_clock_hook_powershell


def _level_communication_rule(level: ExperienceLevel) -> str:
    if level == ExperienceLevel.NOOB:
        return (
            "Communication level `noob`: Speak in warm, ultra-simple plain English (understandable by a 9-year-old). "
            "Never assume terminal, Git, GitHub, or DevOps jargon — use short 1-sentence analogies and give complete copy-paste commands."
        )
    if level == ExperienceLevel.PRO:
        return (
            "Communication level `pro`: Be terse and direct for an experienced developer — skip beginner explanations, "
            "surface exact paths, diffs, metrics, and trade-offs."
        )
    return (
        "Communication level `normal`: Explain decisions and results in clear, concise plain English without unnecessary jargon."
    )


def render_agent_instructions(cfg: VanillaConfig, agent: AgentName) -> str:
    """Render concise, stage-adapted harness instructions for CLAUDE.md or GEMINI.md."""
    preset = cfg.behavior_preset()
    project_name = cfg.project.name if cfg.project else "this project"
    project_type = preset.project_type.value
    mcp_prefix = "mcp__vanilla__" if agent == AgentName.CLAUDE else ""

    lines = [
        f"# Vanilla Harness Instructions ({agent.value.title()})",
        "",
        "## Core Posture",
        f"- **{cfg.tools.core_instruction}**",
        f"- {_level_communication_rule(cfg.user.experience_level)} (Switchable anytime via `vanilla level noob|normal|pro`.)",
    ]
    if cfg.user.owner_name or cfg.user.about:
        who = ", ".join(p for p in (cfg.user.owner_name, cfg.user.about) if p)
        lines.append(f"- **Owner profile:** {who}.")
    if cfg.user.autonomy_notes:
        lines.append(f"- **Autonomy boundary:** {cfg.user.autonomy_notes}")

    lines += ["", "## Responsible Use & Safety Boundary (Do No Harm)"]
    for rule in DO_NO_HARM_RULES:
        lines.append(f"- {rule}")
    lines.append(
        f"- Run `{mcp_prefix}safety_check` (or `vanilla safety check`) before pushing to catch leaked API keys, `.env` files, or real personal emails."
    )

    lines += [
        "",
        "## Token Economy, Always-Loaded Core Skill & 20%–40% Auto-Rotation",
        "- **Treat weekly allowance tokens as a precious resource.** Avoid dumping huge files, logs, or irrelevant skills into context.",
        "- **Core skill always loaded:** `software-engineer` (moderate FP, pragmatic DDD, OpenSpec, Clock/Calculator, honesty rule).",
        f"- **Dynamic skill switching:** Call `{mcp_prefix}skills_route(task)` to activate only the 1–2 skills needed right now (and `{mcp_prefix}skills_search_marketplaces` to discover new Anthropic/Google skills).",
        f"- **Context sweet spot (20%–40%):** Check load via `{mcp_prefix}context_check`; when nearing 40%, save a `<=80`-line capsule via `{mcp_prefix}context_save_capsule` and rotate seamlessly to a fresh window (`vanilla home --resume`).",
        "- **Studio vs Background Coordinator:** Explore ideas in Vanilla Studio (`vanilla home`), reconcile Goal -> Functionalities -> MVP (`studio_save_blueprint`), create Figma-style browser mockups & `01/02/03` animation previews (`design_create_mockup`, `<=3` inspiration sites via `design_inspiration`, wait patiently for user reflection and read `design_read_feedback`), then compile agreed specs via `studio_handoff_to_coordinator` into OpenSpec for the background Coordinator and launch with `vanilla go`.\n",
        "",
        "## Measured, Never Estimated",
    ]
    if cfg.tools.calculator_enabled:
        lines.append(
            f"- **Always use the calculator (`{mcp_prefix}calculate`).** Never do arithmetic, "
            "durations, percentages, counts, or token totals in your head. If a number was not "
            "measured, state that plainly instead of guessing."
        )
    if cfg.tools.clock_enabled:
        lines.append(
            f"- **Always use the clock (`{mcp_prefix}clock_now`, `{mcp_prefix}clock_diff`).** "
            "Never guess the current date, time, or elapsed duration."
        )

    lines += [
        "",
        f"## Project Posture: `{project_name}` (`{project_type}`)",
        f"- {preset.summary}",
    ]
    if preset.use_librarian_zoom_in and cfg.tools.librarian_mode != "disabled":
        lines += [
            "- **3-Step Zoom-In before editing:**",
            f"  1. **Locate:** Use `{mcp_prefix}search_code`, `{mcp_prefix}search_docs`, `{mcp_prefix}find_symbol`, or `{mcp_prefix}search_history` to narrow to 3–5 files.",
            f"  2. **Check hidden links:** Use `{mcp_prefix}related_files` and `{mcp_prefix}file_outline` before modifying signatures or shared modules.",
            "  3. **Read deeply:** Read the chosen functions/sections in full before editing. Never edit from an excerpt alone.",
        ]
    else:
        lines.append(
            "- **Direct reading:** This project is greenfield/small — read files directly rather than relying on heavy search indirection."
        )

    for rule in preset.recommended_rules:
        lines.append(f"- {rule}")

    if cfg.tools.enforce_openspec:
        lines += [
            "",
            "## Spec-Driven Development (OpenSpec — Enforced)",
            "- Keep canonical behavior specs in `openspec/specs/` and active change proposals in `openspec/changes/`.",
            "- Before implementing any non-trivial feature or behavior change, propose/update the OpenSpec change first and validate with `openspec validate`.",
            "- Never hand-edit generated OpenSpec command/skill wrappers; refresh them with `npx openspec update`.",
        ]

    if cfg.tools.modern_web_guidance_enabled:
        lines += [
            "",
            "## Modern Web Guidance (Stored on the Librarian's `web-guidance` Shelf)",
            "- The Modern Web Guidance reference is ~212 pages — **never load it wholesale into context** (protect the 20%–40% context window target).",
            f"- The Librarian stores it on an isolated read-only shelf. Whenever you touch HTML, CSS, or client-side JS/TS UI (dialogs/popovers, forms, dark mode, tables, accessibility, view transitions, images/CWV, sanitization, dates/timezones), pull out ONLY the needed excerpt via `{mcp_prefix}search_docs(query=\"<topic>\", shelf=\"web-guidance\")` (fallback CLI: `npx -y modern-web-guidance@latest search \"<topic>\"`).",
        ]

    if cfg.tools.enforce_pr_simplify_and_review:
        lines += [
            "",
            "## Mandatory Pull Request Gate: Code Simplification -> Code Review",
            "- Every pull request MUST complete these two steps in order on the pending diff BEFORE pushing or opening the PR:",
            "  1. **Code Simplification:** Refine the pending diff for clarity, cohesion, and maintainability while keeping behavior 100% identical (moderate FP & pragmatic DDD).",
            "  2. **Code Review:** Audit the pending diff for correctness bugs, security/edge-case flaws, OpenSpec alignment, and rule compliance; fix every validated finding.",
            "- Only push or open the PR once both passes are clean and tests/linters pass.",
        ]

    if cfg.tools.enforce_moderate_fp_ddd and cfg.tools.engineering_principles:
        lines += ["", "## Engineering Principles (Moderate FP & Pragmatic DDD)"]
        for principle in cfg.tools.engineering_principles:
            lines.append(f"- {principle}")

    if cfg.tools.extra_rules:
        lines += ["", "## Custom User Rules"]
        for rule in cfg.tools.extra_rules:
            lines.append(f"- {rule}")

    if cfg.lanes:
        lines += ["", "## Build Lanes"]
        for lane in cfg.lanes:
            lines.append(
                f"- **{lane.name}** (`{lane.weight}`): queue `{lane.queue_file}`, folder `{lane.folder}`"
            )
        lines.append(
            "- Never modify another lane's folder or queue file. If blocked and needing a human "
            "decision, stop and end your output with `<chain_stop>your question</chain_stop>`."
        )

    lines += [
        "",
        "## The Researcher (External Knowledge)",
        f"- **When to call `{mcp_prefix}research_topic`:**",
        "  1. Whenever the user explicitly asks to research a topic.",
        "  2. Whenever you are unsure about an external library, API, error, medical/scientific fact, or best practice — research instead of guessing.",
        "  3. Whenever a quick external check will better align a design or decision with the user's goals.",
        "- The Researcher always plans a strategy first, searches Google + authoritative portals for the domain (e.g. GitHub/Stack Overflow/YouTube for software, PubMed/arXiv for science/medicine), eyeballs the results, retries if weak without going too far, and returns a concise cited brief.",
        "",
        "## The Accountant (Budgets, Subscriptions & Usage Costs)",
        f"- Monthly budget: `{cfg.accountant.currency} {cfg.accountant.monthly_budget:,.2f}` | Fixed subscriptions: `{cfg.accountant.currency} {cfg.accountant.fixed_monthly_total():,.2f}/mo`.",
        f"- Check spend, GitHub Actions minutes, token totals, and month-end projections via `{mcp_prefix}accounting_report`.",
        f"- Log variable costs via `{mcp_prefix}accounting_log_expense` and weekly subscription allowance readings via `{mcp_prefix}accounting_log_allowance`.",
        "",
        "## Model Switching & Allowance Failover",
        f"- Primary CLI: `{cfg.user.primary_agent.value}` | Auto-failover on usage limits: `{'ON' if cfg.user.auto_failover else 'OFF'}`.",
        "- The user can switch anytime with `vanilla switch claude` or `vanilla switch gemini` (globally or per lane with `--lane <name>`).",
        "",
        "## Continuous Improvement",
        f"- When the user asks to improve this harness or workflow, log it via `{mcp_prefix}improvement_request`.",
        f"- Inspect real metrics via `{mcp_prefix}metrics_summary` and propose improvements via `{mcp_prefix}workflow_observe`.",
        "",
    ]
    return "\n".join(lines)


def render_queue_template(lane: LaneConfig, base_branch: str) -> str:
    model_spec = lane.default_model or "default"
    if lane.default_effort:
        model_spec = f"{model_spec}:{lane.default_effort}"
    return (
        f"# Build Queue: {lane.name} ({lane.weight})\n\n"
        f"Base branch: `{base_branch}`. One fresh unattended session per unticked item.\n\n"
        "Format:\n"
        "```\n"
        f"- [ ] ITEM-1 | build | {model_spec} | Short, self-contained task description\n"
        "```\n\n"
        "Add a line `- [ ] HOLD | check | default | Pause here` to pause the lane cleanly.\n\n"
        "## Queue\n\n"
        "<!-- Add unticked items below -->\n"
    )


# Third-party actions pinned to an exact commit, so a moved tag cannot change what CI runs.
# Dependabot's `github-actions` ecosystem (see `ops.render_dependabot_yml`) bumps both the hash and the
# trailing version comment.
PINNED_ACTIONS: dict[str, tuple[str, str]] = {
    "actions/checkout": ("11d5960a326750d5838078e36cf38b85af677262", "v4.4.0"),
    "actions/setup-node": ("49933ea5288caeca8642d1e84afbd3f7d6820020", "v4.4.0"),
    "astral-sh/setup-uv": ("d4b2f3b6ecc6e67c4457f6d3e41ec42d3d0fcb86", "v5.4.2"),
}
CI_JOB_TIMEOUT_MINUTES = 15


def pinned_action(name: str) -> str:
    """Return `owner/repo@<commit> # vX.Y.Z` for a pinned action."""
    sha, version = PINNED_ACTIONS[name]
    return f"{name}@{sha} # {version}"


def render_github_ci_workflow(
    stack: list[str],
    default_branch: str = "main",
    *,
    self_hosted_labels: list[str] | None = None,
    cloud_first_local_fallback: bool = False,
) -> str:
    """Generate a clean, reliable starter GitHub Actions CI workflow tailored to the project stack.

    When `cloud_first_local_fallback=True`, PRs use GitHub's free monthly cloud minutes (`ubuntu-latest`)
    by default and expose a `workflow_dispatch` `runner=self-hosted` switch so failed/quota-blocked runs
    rerun locally on Vanilla's Docker runners with zero YAML edits.
    """
    has_python = "python" in stack
    has_node = "node/ts" in stack or "typescript" in stack
    if cloud_first_local_fallback and self_hosted_labels:
        labels_json = json.dumps(self_hosted_labels)
        runs_on = f"${{{{ inputs.runner == 'self-hosted' && fromJSON('{labels_json}') || 'ubuntu-latest' }}}}"
        dispatch_block = (
            "  workflow_dispatch:\n"
            "    inputs:\n"
            "      runner:\n"
            "        description: 'Execution target (cloud gift first, or local Docker fallback)'\n"
            "        required: false\n"
            "        default: 'ubuntu-latest'\n"
            "        type: choice\n"
            "        options:\n"
            "          - ubuntu-latest\n"
            "          - self-hosted\n"
        )
    else:
        runs_on = f"[{', '.join(self_hosted_labels)}]" if self_hosted_labels else "ubuntu-latest"
        dispatch_block = ""

    jobs: list[str] = []
    if has_python or not has_node:
        jobs.append(
            "  python-checks:\n"
            f"    runs-on: {runs_on}\n"
            f"    timeout-minutes: {CI_JOB_TIMEOUT_MINUTES}\n"
            "    steps:\n"
            f"      - uses: {pinned_action('actions/checkout')}\n"
            f"      - uses: {pinned_action('astral-sh/setup-uv')}\n"
            "      - run: uv sync\n"
            "      - run: uv run ruff check .\n"
            "      - run: uv run pytest -q\n"
        )
    if has_node:
        jobs.append(
            "  node-checks:\n"
            f"    runs-on: {runs_on}\n"
            f"    timeout-minutes: {CI_JOB_TIMEOUT_MINUTES}\n"
            "    steps:\n"
            f"      - uses: {pinned_action('actions/checkout')}\n"
            f"      - uses: {pinned_action('actions/setup-node')}\n"
            "        with:\n"
            "          node-version: '22'\n"
            "          cache: 'npm'\n"
            "      - run: npm ci\n"
            "      - run: npm test --if-present\n"
        )

    return (
        "# Starter CI pipeline generated by Vanilla\n"
        "name: CI\n\n"
        "on:\n"
        "  push:\n"
        f"    branches: [{default_branch}]\n"
        "  pull_request:\n"
        f"    branches: [{default_branch}]\n"
        f"{dispatch_block}\n"
        "# Least privilege: checks only need to read the code.\n"
        "permissions:\n"
        "  contents: read\n\n"
        "concurrency:\n"
        "  group: ci-${{ github.ref }}\n"
        "  cancel-in-progress: true\n\n"
        "jobs:\n"
        + "\n".join(jobs)
    )


def render_modern_web_guidance_skill() -> str:
    """Portable skill card directing Claude Code and Gemini CLI to the Librarian's web-guidance shelf."""
    return (
        "---\n"
        "name: modern-web-guidance\n"
        "description: Query the Librarian's isolated `web-guidance` shelf (212-page Modern Web Guidance) on demand before editing frontend code.\n"
        "---\n\n"
        "# Modern Web Guidance (Stored in Librarian Shelf)\n\n"
        "Do **not** load all 212 pages into context. Pull out only the exact section you need before writing HTML, CSS, or client-side JS/TS:\n\n"
        "1. **Preferred (zero context bloat):** Call Librarian MCP tool `search_docs(query=\"<topic>\", shelf=\"web-guidance\")`.\n"
        "2. **Fallback CLI:** `npx -y modern-web-guidance@latest search \"<topic>\"`\n\n"
        "Triggers: dialogs/popovers/modals, tables, dark mode, forms/validation/autofill, accessibility, "
        "custom selects, container queries, view transitions, scroll-driven animations, Core Web Vitals, "
        "HTML sanitization, passkeys, Web Components, dates/timezones.\n"
    )


def render_librarian_nudge_hook(cfg: VanillaConfig) -> str:
    """Generate a lightweight, cross-platform PreToolUse hook that nudges Claude to use Vanilla's Librarian.

    Generalized from real workstation logs: catches broad Bash/PowerShell grep/rg/find and Grep/Glob
    calls inside any registered Vanilla project (1 project = 1 repo), caps at 2 nudges per session,
    and never blocks execution.
    """
    project_roots: list[tuple[str, str]] = []
    for proj in cfg.list_projects() or ([cfg.project] if cfg.project else []):
        roots = [proj.path, proj.coordinator_folder, *(ln.folder for ln in proj.lanes)]
        for raw in roots:
            if not raw:
                continue
            norm = str(Path(raw).expanduser()).replace("\\", "/").rstrip("/").lower()
            project_roots.append((norm, proj.name))
    # Match deepest/most specific root first
    project_roots.sort(key=lambda pair: len(pair[0]), reverse=True)
    web_hint = " (or shelf='web-guidance' for UI/CSS/web guidance)" if cfg.tools.modern_web_guidance_enabled else ""
    roots_literal = json.dumps(project_roots, indent=4)

    template = r'''"""Lightweight PreToolUse hook generated by Vanilla.

Nudges Claude to use Vanilla's Librarian MCP tools before broad repo searches.
Never blocks tool execution and caps at 2 nudges per session.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile

MAX_NUDGES_PER_SESSION = 2
PROJECT_ROOTS: list[list[str]] = __PROJECT_ROOTS__

_BROAD_SHELL_RE = re.compile(
    r"(?:^|[;&\n]\s*)"
    r"(?:cd\s+[^;&\n]+\s*&&\s*)?"
    r"(?:"
    r"rg\b"
    r"|git\s+grep\b"
    r"|grep\b[^|\n;&]*\s-[A-Za-z]*[rR]"
    r"|find\s+(?:\.|src|app|backend|frontend|docs|openspec|scripts|tests)\b"
    r"|Select-String\b[^|\n;&]*(?:-Recurse|\*)"
    r")",
    re.IGNORECASE,
)


def match_project(cwd: str) -> str | None:
    norm = (cwd or "").replace("\\", "/").rstrip("/").lower()
    if not norm:
        return None
    for root, name in PROJECT_ROOTS:
        if norm == root or norm.startswith(root + "/"):
            return name
    return None


def is_broad_search(tool: str, tool_input: dict) -> bool:
    if tool == "Grep":
        path = (tool_input.get("path") or "").strip().rstrip("/\\")
        if not path:
            return True
        return "." not in os.path.basename(path)
    if tool == "Glob":
        pattern = tool_input.get("pattern") or ""
        return "**" in pattern
    if tool in ("Bash", "PowerShell"):
        cmd = tool_input.get("command") or ""
        return bool(_BROAD_SHELL_RE.search(cmd))
    return False


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0

    project_name = match_project(str(data.get("cwd") or ""))
    if not project_name:
        return 0

    tool = data.get("tool_name") or ""
    tool_input = data.get("tool_input") or {}
    if not isinstance(tool_input, dict) or not is_broad_search(tool, tool_input):
        return 0

    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or "default"))
    marker = os.path.join(tempfile.gettempdir(), f"vanilla-librarian-nudge-{sid}.cnt")
    count = 0
    try:
        if os.path.exists(marker):
            with open(marker, encoding="utf-8") as fh:
                count = int((fh.read() or "0").strip())
    except (OSError, ValueError):
        count = 0

    if count >= MAX_NUDGES_PER_SESSION:
        return 0

    try:
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(str(count + 1))
    except OSError:
        pass

    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": (
                        f"Reminder: Vanilla's Librarian MCP server indexes project '{project_name}'. "
                        "Load and use mcp__vanilla__* (search_code, search_specs, search_docs, "
                        f"find_symbol, find_callers, related_files) with project='{project_name}'"
                        "__WEB_HINT__ before running broad repo searches."
                    ),
                }
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
    return template.replace("__PROJECT_ROOTS__", roots_literal).replace("__WEB_HINT__", web_hint)


def render_claude_plugins_snippet() -> dict[str, object]:
    """Recommended Claude Code plugin config (code-simplifier + GoogleChrome/modern-web-guidance)."""
    return {
        "enabledPlugins": {
            "code-simplifier@claude-plugins-official": True,
            "modern-web-guidance@googlechrome": True,
        },
        "extraKnownMarketplaces": {
            "googlechrome": {
                "source": {"source": "github", "repo": "GoogleChrome/modern-web-guidance"}
            }
        },
    }


def resolve_mcp_stdio_command(*, profile: str = "core") -> list[str]:
    """Resolve an executable stdio command that works out-of-the-box on Windows, macOS, and Linux.

    Prefers a globally installed `vanilla` binary if on PATH; otherwise uses the active virtualenv's
    `sys.executable -m vanilla.cli` so users who ran `uv sync` connect MCP cleanly on the first try.
    """
    args = ["mcp", "serve", "--transport", "stdio", "--profile", profile]
    found = shutil.which("vanilla")
    if found:
        return [found, *args]
    return [sys.executable, "-m", "vanilla.cli", *args]


def apply_generated_files(cfg: VanillaConfig, home: Path | None = None) -> list[Path]:
    """Write generated instructions, MCP snippets, hooks, and queue templates under Vanilla home."""
    root = home or vanilla_home()
    gen_dir = root / "generated"
    hooks_dir = root / "hooks"
    gen_dir.mkdir(parents=True, exist_ok=True)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    stdio_cmd = resolve_mcp_stdio_command(profile="core")

    # 1. Agent instruction files + MCP snippets (Claude Code, Gemini CLI, and Antigravity)
    for agent in AgentName:
        backend = get_backend(agent)
        inst_path = gen_dir / backend.instruction_filename()
        inst_path.write_text(render_agent_instructions(cfg, agent), encoding="utf-8")
        written.append(inst_path)

        mcp_stdio = backend.mcp_config_snippet(stdio_command=stdio_cmd)
        mcp_http = backend.mcp_config_snippet(
            http_url=f"http://{cfg.tools.mcp_host}:{cfg.tools.mcp_port}/mcp"
        )
        stdio_path = gen_dir / f"{agent.value}-mcp-stdio.json"
        http_path = gen_dir / f"{agent.value}-mcp-http.json"
        stdio_path.write_text(json.dumps(mcp_stdio, indent=2) + "\n", encoding="utf-8")
        http_path.write_text(json.dumps(mcp_http, indent=2) + "\n", encoding="utf-8")
        written.extend([stdio_path, http_path])

    # 1b. Antigravity-compatible rules & MCP snippet
    ag_md = gen_dir / "ANTIGRAVITY.md"
    ag_md.write_text(
        render_agent_instructions(cfg, AgentName.GEMINI).replace(
            "# Vanilla Harness Instructions (Gemini)",
            "# Vanilla Harness Instructions (Antigravity)",
        ),
        encoding="utf-8",
    )
    ag_mcp = gen_dir / "antigravity-mcp.json"
    ag_mcp.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "vanilla": {
                        "command": stdio_cmd[0],
                        "args": stdio_cmd[1:],
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    written.extend([ag_md, ag_mcp])

    # 2. Cross-platform clock hooks + Librarian PreToolUse nudge hook + Git Secret & PII Leak Guard
    sh_hook = hooks_dir / "local-clock.sh"
    ps_hook = hooks_dir / "local-clock.ps1"
    nudge_hook = hooks_dir / "nudge-librarian.py"
    safety_hook = hooks_dir / "git-secret-pii-guard.sh"
    sh_hook.write_text(render_clock_hook_bash(), encoding="utf-8")
    nudge_hook.write_text(render_librarian_nudge_hook(cfg), encoding="utf-8")
    safety_hook.write_text(render_git_safety_hook(strict=True), encoding="utf-8")
    for executable in (sh_hook, nudge_hook, safety_hook):
        try:
            executable.chmod(0o755)
        except OSError:
            pass
    ps_hook.write_text(render_clock_hook_powershell(), encoding="utf-8")
    written.extend([sh_hook, ps_hook, nudge_hook, safety_hook])

    # 3. Claude hooks snippet (UserPromptSubmit clock + PreToolUse Librarian nudge)
    hook_cmd = (
        f'powershell -NoProfile -ExecutionPolicy Bypass -File "{ps_hook}"'
        if platform.system() == "Windows"
        else f'bash "{sh_hook}"'
    )
    nudge_cmd = f'"{sys.executable}" "{nudge_hook}"'
    claude_hooks: dict[str, object] = {
        "UserPromptSubmit": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": hook_cmd,
                        "timeout": 10,
                    }
                ]
            }
        ]
    }
    if cfg.tools.librarian_mode != "disabled":
        claude_hooks["PreToolUse"] = [
            {
                "matcher": "Bash|PowerShell|Grep|Glob",
                "hooks": [
                    {
                        "type": "command",
                        "command": nudge_cmd,
                        "timeout": 5,
                    }
                ],
            }
        ]
    claude_hook_snippet = {"hooks": claude_hooks}
    hook_json = gen_dir / "claude-clock-hook.json"
    hook_json.write_text(json.dumps(claude_hook_snippet, indent=2) + "\n", encoding="utf-8")
    written.append(hook_json)

    # 3b. Portable Modern Web Guidance skill card + Claude plugins snippet (code-simplifier + modern-web-guidance)
    if cfg.tools.modern_web_guidance_enabled:
        skill_dir = gen_dir / "skills" / "modern-web-guidance"
        skill_dir.mkdir(parents=True, exist_ok=True)
        skill_file = skill_dir / "SKILL.md"
        skill_file.write_text(render_modern_web_guidance_skill(), encoding="utf-8")
        written.append(skill_file)

    plugins_json = gen_dir / "claude-plugins.json"
    plugins_json.write_text(json.dumps(render_claude_plugins_snippet(), indent=2) + "\n", encoding="utf-8")
    written.append(plugins_json)

    # 4. Lane queue templates + starter CI/CD workflow (under generated/ so existing repos stay untouched unless asked)
    if cfg.project:
        ci_dir = gen_dir / "ci"
        ci_dir.mkdir(parents=True, exist_ok=True)
        ci_file = ci_dir / "ci.yml"
        ci_file.write_text(
            render_github_ci_workflow(
                cfg.project.stack,
                cfg.project.default_branch,
                self_hosted_labels=cfg.local_runners.labels if cfg.local_runners.enabled else None,
                cloud_first_local_fallback=(
                    cfg.local_runners.enabled
                    and cfg.local_runners.routing_mode == "cloud_first_local_fallback"
                ),
            ),
            encoding="utf-8",
        )
        written.append(ci_file)

    if cfg.local_runners.enabled and cfg.local_runners.runner_count > 0:
        from vanilla.local_runners import write_runners_compose

        written.append(write_runners_compose(cfg, home=root))

    if cfg.project and cfg.lanes:
        q_dir = gen_dir / "queues"
        q_dir.mkdir(parents=True, exist_ok=True)
        for lane in cfg.lanes:
            q_file = q_dir / Path(lane.queue_file).name
            q_file.write_text(
                render_queue_template(lane, cfg.project.default_branch), encoding="utf-8"
            )
            written.append(q_file)

    return written
