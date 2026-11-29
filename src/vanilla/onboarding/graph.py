"""LangGraph-powered strict 9-step onboarding state machine.

Guarantees NO step is skipped:
- Every node asserts all preceding steps exist in `completed_steps`.
- SqliteSaver persists state after every node so an interrupted run resumes at the exact next step.
- Works interactively in the terminal (with live `? <question>` Q&A via Claude/Gemini),
  non-interactively with `--yes`, or deterministically in unit tests via `ScriptedPrompter`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Protocol

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from vanilla.config import (
    DEFAULT_CORE_INSTRUCTION,
    AccountantConfig,
    AgentName,
    EnvironmentProfile,
    HardwareProfile,
    LaneConfig,
    MetricsConfig,
    ProjectConfig,
    ProjectType,
    ResearcherConfig,
    SubscriptionEntry,
    ToolsConfig,
    UserProfile,
    VanillaConfig,
    WeeklyRoutineConfig,
    preset_for,
    save_config,
    vanilla_home,
)
from vanilla.discovery import discover_environment, discover_hardware, inspect_repository
from vanilla.installer import HardwareTier, build_install_plan, execute_install_plan
from vanilla.onboarding.explainer import STEP_EXPLANATIONS, answer_onboarding_question
from vanilla.onboarding.state import (
    ONBOARDING_STEPS,
    OnboardingState,
    assert_prerequisites,
    mark_completed,
    validate_all_steps_completed,
)
from vanilla.templates import apply_generated_files, render_github_ci_workflow
from vanilla.tools.librarian import BuiltinLibrarian


class Prompter(Protocol):
    def show_panel(self, title: str, body: str) -> None: ...
    def show_info(self, text: str) -> None: ...
    def ask_text(self, label: str, default: str = "", *, step: str = "") -> str: ...
    def ask_choice(self, label: str, choices: list[str], default: str, *, step: str = "") -> str: ...
    def ask_confirm(self, label: str, default: bool = True, *, step: str = "") -> bool: ...


class RichTerminalPrompter:
    """Interactive terminal prompter supporting `? <question>` Q&A at any step."""

    def __init__(
        self,
        console: Console | None = None,
        *,
        preferred_agent: AgentName = AgentName.CLAUDE,
        allow_llm_qa: bool = True,
    ):
        self.console = console or Console()
        self.preferred_agent = preferred_agent
        self.allow_llm_qa = allow_llm_qa

    def show_panel(self, title: str, body: str) -> None:
        self.console.print(Panel(body, title=f"[bold cyan]{title}[/bold cyan]", expand=False))

    def show_info(self, text: str) -> None:
        self.console.print(text)

    def _maybe_answer_question(self, raw: str, step: str) -> bool:
        stripped = raw.strip()
        if stripped.startswith("?"):
            q = stripped[1:].strip() or "Explain this step in plain language."
            ans = answer_onboarding_question(
                step, q, preferred_agent=self.preferred_agent, allow_llm=self.allow_llm_qa
            )
            self.console.print(Panel(ans, title="[yellow]Answer[/yellow]", expand=False))
            return True
        return False

    def ask_text(self, label: str, default: str = "", *, step: str = "") -> str:
        while True:
            val = Prompt.ask(f"{label} [dim](type '? <question>' to ask)[/dim]", default=default)
            if self._maybe_answer_question(val, step):
                continue
            return val.strip()

    def ask_choice(self, label: str, choices: list[str], default: str, *, step: str = "") -> str:
        choice_str = "/".join(choices)
        while True:
            val = Prompt.ask(f"{label} [{choice_str}]", default=default)
            if self._maybe_answer_question(val, step):
                continue
            if val.strip() in choices:
                return val.strip()
            self.console.print(f"[red]Please choose one of: {', '.join(choices)}[/red]")

    def ask_confirm(self, label: str, default: bool = True, *, step: str = "") -> bool:
        return Confirm.ask(label, default=default)


class NonInteractivePrompter:
    """Accepts every computed default automatically while still traversing all 9 graph nodes."""

    def __init__(self, overrides: dict[str, Any] | None = None):
        self.overrides = overrides or {}
        self.messages: list[str] = []

    def show_panel(self, title: str, body: str) -> None:
        self.messages.append(f"[{title}]\n{body}")

    def show_info(self, text: str) -> None:
        self.messages.append(text)

    def ask_text(self, label: str, default: str = "", *, step: str = "") -> str:
        return str(self.overrides.get(label, default))

    def ask_choice(self, label: str, choices: list[str], default: str, *, step: str = "") -> str:
        val = str(self.overrides.get(label, default))
        return val if val in choices else default

    def ask_confirm(self, label: str, default: bool = True, *, step: str = "") -> bool:
        val = self.overrides.get(label, default)
        return bool(val)


def _default_lanes(project_path: Path, hw: HardwareProfile, agent: AgentName) -> list[LaneConfig]:
    """Generate hardware-appropriate default capacity lanes."""
    base_slots: list[tuple[str, str, str, str]] = [
        ("primary", "primary", "docs/build-queue-primary.md", "Heaviest, highest-risk work"),
        ("secondary", "secondary", "docs/build-queue-secondary.md", "Medium features & refactors"),
        ("accessory", "accessory", "docs/build-queue-accessory.md", "Small, independent fixes & docs"),
    ]
    count = max(1, min(len(base_slots), hw.recommended_max_lanes))
    lanes: list[LaneConfig] = []
    for idx in range(count):
        name, weight, queue, desc = base_slots[idx]
        folder = str(project_path if idx == 0 else project_path.parent / f"{project_path.name}-{name}")
        lanes.append(
            LaneConfig(
                name=name,
                folder=folder,
                queue_file=queue,
                weight=weight,  # type: ignore[arg-type]
                description=desc,
                agent=agent,
                test_workers=hw.recommended_test_workers,
            )
        )
    return lanes


def build_onboarding_graph(
    prompter: Prompter,
    *,
    home: Path | None = None,
    checkpointer: Any | None = None,
    project_path_default: Path | None = None,
) -> Any:
    """Build and compile the strict 9-step LangGraph onboarding workflow."""
    resolved_home = home or vanilla_home()

    def welcome_and_overview(state: OnboardingState) -> OnboardingState:
        step = "welcome_and_overview"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 1/9 — How Vanilla Works", STEP_EXPLANATIONS[step])
        ack = prompter.ask_confirm("Ready to start environment & hardware discovery?", default=True, step=step)
        if not ack:
            return {"aborted": True, "current_step": step}
        return {
            "overview_acknowledged": True,
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def discover_environment_node(state: OnboardingState) -> OnboardingState:
        step = "discover_environment"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 2/9 — Environment Discovery", STEP_EXPLANATIONS[step])
        env = discover_environment()
        lines = [
            f"OS: {env.os_name} {env.os_release}" + (" (WSL)" if env.is_wsl else ""),
            f"Host: {env.hostname} | Shell: {env.shell} | Python: {env.python_version}",
            "Detected tools:",
        ]
        for tool_name, avail in env.tools.items():
            mark = "OK" if avail.installed else "missing"
            ver = f" ({avail.version})" if avail.version else ""
            lines.append(f"  - {tool_name:8s}: {mark}{ver}")
        prompter.show_info("\n".join(lines))
        return {
            "environment": env.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def discover_hardware_node(state: OnboardingState) -> OnboardingState:
        step = "discover_hardware"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 3/9 — Full Hardware Discovery", STEP_EXPLANATIONS[step])
        hw = discover_hardware(project_path_default or Path.cwd())
        gpu_lines = (
            [
                f"  - {g.name} ({g.vendor}"
                + (f", {g.vram_mb} MB VRAM" if g.vram_mb else "")
                + (f", cap {g.power_limit_w} W" if g.power_limit_w else "")
                + ")"
                for g in hw.gpus
            ]
            if hw.gpus
            else ["  - None detected (CPU mode)"]
        )
        prompter.show_info(
            "\n".join(
                [
                    f"CPU: {hw.cpu_model} ({hw.cpu_physical_cores} physical / {hw.cpu_logical_cores} logical threads)",
                    f"RAM: {hw.ram_available_gb:.1f} GB available of {hw.ram_total_gb:.1f} GB",
                    f"Disk: {hw.disk_free_gb:.1f} GB free of {hw.disk_total_gb:.1f} GB",
                    "GPU(s):",
                    *gpu_lines,
                    "",
                    f"Hardware recommendation: up to {hw.recommended_max_lanes} parallel lane(s), "
                    f"{hw.recommended_test_workers} test worker(s)/lane, Librarian device={hw.recommended_librarian_device}.",
                ]
            )
        )
        return {
            "hardware": hw.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def discover_objectives_node(state: OnboardingState) -> OnboardingState:
        step = "discover_objectives"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 4/9 — Objectives & AI CLI", STEP_EXPLANATIONS[step])

        env = EnvironmentProfile.model_validate(state["environment"])
        claude_ok = env.tools.get("claude", None) and env.tools["claude"].installed
        gemini_ok = env.tools.get("gemini", None) and env.tools["gemini"].installed
        default_cli = "claude" if claude_ok or not gemini_ok else "gemini"

        owner_name = prompter.ask_text("Your name or handle (optional)", default="", step=step)
        cli_choice = prompter.ask_choice(
            "Which terminal AI CLI(s) do you want Vanilla configured for?",
            ["claude", "gemini", "both"],
            default="both" if (claude_ok and gemini_ok) else default_cli,
            step=step,
        )
        if cli_choice == "both":
            primary_str = prompter.ask_choice(
                "Which CLI should be the primary default?",
                ["claude", "gemini"],
                default=default_cli,
                step=step,
            )
            primary_agent = AgentName(primary_str)
            enabled_agents = [AgentName.CLAUDE, AgentName.GEMINI]
        else:
            primary_agent = AgentName(cli_choice)
            enabled_agents = [primary_agent]

        if isinstance(prompter, RichTerminalPrompter):
            prompter.preferred_agent = primary_agent

        auto_failover = prompter.ask_confirm(
            "Automatically switch lanes to the alternate CLI (Claude <-> Gemini) when one hits a usage limit?",
            default=(len(enabled_agents) > 1),
            step=step,
        )
        plain_lang = prompter.ask_confirm(
            "Should agents explain results in plain language (minimal jargon)?",
            default=True,
            step=step,
        )
        raw_objectives = prompter.ask_text(
            "Main objectives for your AI factory (comma-separated)",
            default="ship reliable features faster, keep docs accurate, prevent regressions",
            step=step,
        )
        objectives = [o.strip() for o in raw_objectives.split(",") if o.strip()]
        autonomy = prompter.ask_text(
            "What actions always require your explicit approval?",
            default="releases/tags, destructive deletes, schema/infra/CI workflow changes",
            step=step,
        )
        profile = UserProfile(
            owner_name=owner_name,
            plain_language=plain_lang,
            primary_agent=primary_agent,
            enabled_agents=enabled_agents,
            auto_failover=auto_failover,
            objectives=objectives,
            autonomy_notes=autonomy,
        )
        return {
            "user_profile": profile.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def provision_software_node(state: OnboardingState) -> OnboardingState:
        step = "provision_software"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 5/10 — Hardware-Matched Software Provisioning", STEP_EXPLANATIONS[step])

        env = EnvironmentProfile.model_validate(state["environment"])
        hw = HardwareProfile.model_validate(state["hardware"])
        user = UserProfile.model_validate(state["user_profile"])

        gpu_opt = False
        probe_plan = build_install_plan(env, hw, desired_agents=user.enabled_agents)
        if probe_plan.hardware_tier == HardwareTier.GPU_WORKSTATION:
            gpu_opt = prompter.ask_confirm(
                "This machine qualifies as a GPU workstation — include the optional reliable GPU Librarian stack (PyTorch + BGE)?",
                default=False,
                step=step,
            )
        plan = build_install_plan(
            env,
            hw,
            desired_agents=user.enabled_agents,
            include_gpu_librarian=gpu_opt,
        )

        lines = [
            f"Hardware tier: {plan.hardware_tier.value} | Package manager: {plan.package_manager}"
            + (f" | CUDA wheel: {plan.cuda_wheel_tag}" if plan.cuda_wheel_tag else ""),
            "Software plan:",
        ]
        for act in plan.actions:
            status = "OK (installed)" if act.already_installed else f"INSTALL ({act.version_spec})"
            cmd_str = f"  -> {' '.join(act.command)}" if (not act.already_installed and act.command) else ""
            lines.append(f"  - {act.component:20s}: {status}{cmd_str}")
        prompter.show_info("\n".join(lines))

        applied_results: list[dict[str, Any]] = []
        if plan.pending_actions:
            run_now = prompter.ask_confirm(
                f"Install {len(plan.pending_actions)} missing component(s) now? (No = skip for now; run `vanilla setup --apply` later)",
                default=False,
                step=step,
            )
            if run_now:
                res = execute_install_plan(plan, dry_run=False)
                for r in res:
                    applied_results.append({"component": r.component, "ok": r.ok, "skipped": r.skipped})
                    if not r.skipped:
                        mark = "OK" if r.ok else f"FAILED (rc={r.returncode})"
                        prompter.show_info(f"  [{mark}] {r.component}")

        return {
            "install_plan": {
                "hardware_tier": plan.hardware_tier.value,
                "package_manager": plan.package_manager,
                "cuda_wheel_tag": plan.cuda_wheel_tag,
                "pending_count": len(plan.pending_actions),
                "results": applied_results,
            },
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def discover_project_node(state: OnboardingState) -> OnboardingState:
        step = "discover_project"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 5/9 — First Project & Project Type", STEP_EXPLANATIONS[step])

        default_path = str((project_path_default or Path.cwd()).resolve())
        raw_path = prompter.ask_text("Path to your first project folder", default=default_path, step=step)
        proj_path = Path(raw_path).expanduser().resolve()
        insp = inspect_repository(proj_path)

        prompter.show_info(
            "\n".join(
                [
                    f"Inspected: {insp.path}",
                    f"  Git repo: {'yes' if insp.is_git_repo else 'no'} | Branch: {insp.current_branch} | Commits: {insp.commit_count}",
                    f"  Code size: {insp.code_lines:,} lines across {insp.code_files:,} files | Stack: {', '.join(insp.stack) or 'undetected'}",
                    f"  Suggested project type: {insp.suggested_type.value} ({insp.suggestion_reason})",
                ]
            )
        )

        proj_name = prompter.ask_text("Project name", default=proj_path.name, step=step)
        ptype_str = prompter.ask_choice(
            "Select project type (adjusts Librarian, guardrails, and sizing)",
            [p.value for p in ProjectType],
            default=insp.suggested_type.value,
            step=step,
        )
        ptype = ProjectType(ptype_str)
        preset = preset_for(ptype)
        prompter.show_info(
            f"Posture applied for `{ptype.value}`: {preset.summary}\n"
            f"  Librarian Zoom-In: {'ON' if preset.use_librarian_zoom_in else 'OFF (read directly)'} | "
            f"Context target: {int(preset.context_target[0]*100)}-{int(preset.context_target[1]*100)}% (flag {int(preset.context_flag*100)}%)"
        )

        default_branch = prompter.ask_text(
            "Working/base branch for build lanes", default=insp.current_branch or "main", step=step
        )
        release_branch = prompter.ask_text("Release branch", default="main", step=step)

        proj = ProjectConfig(
            name=proj_name,
            path=str(proj_path),
            remote=insp.remote,
            default_branch=default_branch,
            release_branch=release_branch,
            project_type=ptype,
            stack=insp.stack,
            objectives=list(state["user_profile"].get("objectives", [])),
            coordinator_folder=str(proj_path.parent / f"{proj_path.name}-coordinator"),
        )
        return {
            "project": proj.model_dump(mode="json"),
            "repo_inspection": {
                "code_lines": insp.code_lines,
                "code_files": insp.code_files,
                "commit_count": insp.commit_count,
                "suggested_type": insp.suggested_type.value,
            },
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def setup_github_and_cicd_node(state: OnboardingState) -> OnboardingState:
        step = "setup_github_and_cicd"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 7/12 — GitHub Account & CI/CD Pipeline", STEP_EXPLANATIONS[step])

        import os
        import subprocess

        proj = ProjectConfig.model_validate(state["project"])
        gh_logged_in = False
        gh_account = ""
        if os.environ.get("VANILLA_SKIP_GH") != "1":
            try:
                proc = subprocess.run(
                    ["gh", "auth", "status"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if proc.returncode == 0:
                    gh_logged_in = True
                    out = (proc.stdout or "") + (proc.stderr or "")
                    for ln in out.splitlines():
                        if "account" in ln.lower():
                            gh_account = ln.strip()
                            break
            except (OSError, subprocess.TimeoutExpired):
                pass

        if gh_logged_in:
            prompter.show_info(f"GitHub CLI is signed in ({gh_account or 'authenticated'}).")
        else:
            prompter.show_info(
                "GitHub CLI is not signed in yet. To set up GitHub in 2 minutes:\n"
                "  1. Create a free account at https://github.com/signup (if you don't have one)\n"
                "  2. Run `gh auth login` in your terminal and follow the browser sign-in prompt\n"
                "  3. Create a repo with `gh repo create <name> --private --source=. --push`"
            )

        proj_path = Path(proj.path)
        existing_ci = list((proj_path / ".github" / "workflows").glob("*.y*ml")) if proj_path.is_dir() else []
        write_ci = False
        if existing_ci:
            prompter.show_info(
                f"Existing CI workflow(s) detected: {', '.join(p.name for p in existing_ci)}."
            )
        else:
            write_ci = prompter.ask_confirm(
                f"Generate a starter GitHub Actions CI workflow (`.github/workflows/ci.yml`) tailored to `{', '.join(proj.stack) or 'python'}`?",
                default=False,
                step=step,
            )

        return {
            "github_cicd": {
                "gh_logged_in": gh_logged_in,
                "gh_account": gh_account,
                "existing_workflows": [p.name for p in existing_ci],
                "write_starter_ci": write_ci,
            },
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def configure_lanes_node(state: OnboardingState) -> OnboardingState:
        step = "configure_lanes"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 6/9 — Build Lanes", STEP_EXPLANATIONS[step])

        hw = HardwareProfile.model_validate(state["hardware"])
        proj = ProjectConfig.model_validate(state["project"])
        user = UserProfile.model_validate(state["user_profile"])
        lanes = _default_lanes(Path(proj.path), hw, user.primary_agent)

        while True:
            summary_lines = [
                f"Configured lanes ({len(lanes)}; hardware recommends up to {hw.recommended_max_lanes}):"
            ]
            for ln in lanes:
                summary_lines.append(
                    f"  - {ln.name} ({ln.weight}) | agent={ln.agent.value if ln.agent else user.primary_agent.value} | "
                    f"queue={ln.queue_file} | folder={ln.folder}"
                )
            prompter.show_info("\n".join(summary_lines))

            action = prompter.ask_choice(
                "Lanes action",
                ["accept", "add", "remove"],
                default="accept",
                step=step,
            )
            if action == "accept":
                break
            if action == "add":
                name = prompter.ask_text("New lane name (e.g. docs, mobile, bugfix)", default="custom", step=step)
                if any(x.name == name for x in lanes):
                    prompter.show_info(f"Lane '{name}' already exists.")
                    continue
                weight = prompter.ask_choice(
                    "Lane weight", ["primary", "secondary", "accessory", "custom"], default="custom", step=step
                )
                folder = prompter.ask_text(
                    "Lane working folder",
                    default=str(Path(proj.path).parent / f"{Path(proj.path).name}-{name}"),
                    step=step,
                )
                queue = prompter.ask_text(
                    "Queue file path (relative to repo)",
                    default=f"docs/build-queue-{name}.md",
                    step=step,
                )
                lane_agent = prompter.ask_choice(
                    "Agent CLI for this lane",
                    ["claude", "gemini"],
                    default=user.primary_agent.value,
                    step=step,
                )
                lanes.append(
                    LaneConfig(
                        name=name,
                        folder=folder,
                        queue_file=queue,
                        weight=weight,  # type: ignore[arg-type]
                        agent=AgentName(lane_agent),
                        test_workers=hw.recommended_test_workers,
                    )
                )
            elif action == "remove":
                if not lanes:
                    prompter.show_info("No lanes left to remove.")
                    continue
                target = prompter.ask_choice(
                    "Which lane to remove?", [x.name for x in lanes], default=lanes[-1].name, step=step
                )
                lanes = [x for x in lanes if x.name != target]

        return {
            "lanes": [ln.model_dump(mode="json") for ln in lanes],
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def configure_budget_and_accounting_node(state: OnboardingState) -> OnboardingState:
        step = "configure_budget_and_accounting"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 9/12 — Budget, Cost Estimate & Accountant", STEP_EXPLANATIONS[step])

        user = UserProfile.model_validate(state["user_profile"])
        currency = prompter.ask_choice("Billing currency", ["USD", "EUR", "GBP"], default="USD", step=step)
        budget_raw = prompter.ask_text(f"Monthly AI & CI budget ({currency})", default="150", step=step)
        try:
            monthly_budget = max(0.0, float(budget_raw))
        except ValueError:
            monthly_budget = 150.0

        subs: list[SubscriptionEntry] = []
        if AgentName.CLAUDE in user.enabled_agents:
            c_cost = prompter.ask_text(
                f"Claude monthly subscription cost ({currency}, 0 if pay-per-token API)", default="100", step=step
            )
            try:
                val = max(0.0, float(c_cost))
            except ValueError:
                val = 100.0
            if val > 0:
                subs.append(
                    SubscriptionEntry(
                        name="Claude Subscription",
                        provider="claude",
                        monthly_cost=val,
                        weekly_allowance_note="Track weekly cap via `vanilla account log-allowance claude <pct>`",
                    )
                )
        if AgentName.GEMINI in user.enabled_agents:
            g_cost = prompter.ask_text(
                f"Gemini monthly subscription cost ({currency}, 0 if free tier or API)", default="20", step=step
            )
            try:
                val = max(0.0, float(g_cost))
            except ValueError:
                val = 20.0
            if val > 0:
                subs.append(
                    SubscriptionEntry(
                        name="Gemini Subscription",
                        provider="gemini",
                        monthly_cost=val,
                        weekly_allowance_note="Track weekly cap via `vanilla account log-allowance gemini <pct>`",
                    )
                )

        self_hosted = prompter.ask_confirm(
            "Do you use self-hosted GitHub Actions runners ($0/min billed by GitHub)?",
            default=False,
            step=step,
        )
        included_min = 0 if self_hosted else 2000

        acct = AccountantConfig(
            enabled=True,
            currency=currency,
            monthly_budget=monthly_budget,
            subscriptions=subs,
            github_included_actions_minutes=included_min,
            self_hosted_runners=self_hosted,
        )
        fixed_total = acct.fixed_monthly_total()
        headroom = round(monthly_budget - fixed_total, 2)
        prompter.show_info(
            f"Initial monthly cost estimate:\n"
            f"  - Fixed subscriptions: {currency} {fixed_total:,.2f}/mo\n"
            f"  - Monthly budget:      {currency} {monthly_budget:,.2f}/mo\n"
            f"  - Variable headroom:   {currency} {headroom:,.2f}/mo "
            f"(CI runners: {'self-hosted $0/min' if self_hosted else f'{included_min:,} free hosted min/mo'})"
        )
        return {
            "accountant": acct.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def configure_weekly_routine_node(state: OnboardingState) -> OnboardingState:
        step = "configure_weekly_routine"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 7/9 — Weekly Routine", STEP_EXPLANATIONS[step])

        user = UserProfile.model_validate(state["user_profile"])
        enabled = prompter.ask_confirm("Enable the weekly Head Librarian + Coordinator Site Check routine?", default=True, step=step)
        if not enabled:
            routine = WeeklyRoutineConfig(enabled=False, head_librarian_enabled=False, site_check_enabled=False)
        else:
            day = prompter.ask_choice(
                "Which day of the week should the routine run?",
                ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
                default="friday",
                step=step,
            )
            hour_str = prompter.ask_text("Start hour (0-23, local time)", default="7", step=step)
            hour = int(hour_str) if hour_str.isdigit() and 0 <= int(hour_str) <= 23 else 7
            hl_on = prompter.ask_confirm(
                "Run Step 1 — Head Librarian housekeeping (maps, broken links, health X-ray, no code edits)?",
                default=True,
                step=step,
            )
            res_on = prompter.ask_confirm(
                "Run Step 2 — Weekly Researcher (vulnerabilities/Dependabot, tech-stack updates, & AI model context-window check for 20-40% lane sizing)?",
                default=True,
                step=step,
            )
            extra_topics: list[str] = []
            if res_on:
                raw_topics = prompter.ask_text(
                    "Any extra weekly research topics to watch (comma-separated, optional)",
                    default="",
                    step=step,
                )
                extra_topics = [t.strip() for t in raw_topics.split(",") if t.strip()]
            sc_on = prompter.ask_confirm(
                "Run Step 4 — Read-only Coordinator Site Check (1-page Executive Brief + next week's plan)?",
                default=True,
                step=step,
            )
            acct_on = prompter.ask_confirm(
                "Run Step 3 — Weekly Accountant (monthly budget vs spend, Actions minutes, token usage & allowances)?",
                default=True,
                step=step,
            )
            routine = WeeklyRoutineConfig(
                enabled=True,
                day_of_week=day,  # type: ignore[arg-type]
                hour=hour,
                minute=0,
                head_librarian_enabled=hl_on,
                head_librarian_agent=user.primary_agent,
                research_enabled=res_on,
                research_extra_topics=extra_topics,
                accountant_enabled=acct_on,
                site_check_enabled=sc_on,
                site_check_agent=user.primary_agent,
            )

        return {
            "weekly_routine": routine.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def configure_tools_and_rules_node(state: OnboardingState) -> OnboardingState:
        step = "configure_tools_and_rules"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 8/9 — Clock, Calculator, Rules & Light Metrics", STEP_EXPLANATIONS[step])

        proj = ProjectConfig.model_validate(state["project"])
        preset = preset_for(proj.project_type)

        clock_on = prompter.ask_confirm("Give the model the exact host Clock tool (MCP + hook)?", default=True, step=step)
        calc_on = prompter.ask_confirm("Give the model the deterministic Calculator tool (MCP)?", default=True, step=step)
        research_on = prompter.ask_confirm(
            "Enable the Researcher (strategy-first Google + domain portals like PubMed, arXiv, GitHub, StackOverflow, YouTube)?",
            default=True,
            step=step,
        )
        research_prof = "software"
        if research_on:
            research_prof = prompter.ask_choice(
                "Primary research domain/profession (auto-detection still adapts per question)",
                ["software", "medical", "science", "engineering", "legal", "finance", "general"],
                default="software",
                step=step,
            )
        lib_mode = prompter.ask_choice(
            "Librarian search mode",
            ["builtin", "external", "disabled"],
            default="builtin",
            step=step,
        )
        ext_url = "http://127.0.0.1:8765/mcp"
        if lib_mode == "external":
            ext_url = prompter.ask_text("External librarian-mcp HTTP URL", default=ext_url, step=step)

        fp_ddd_on = prompter.ask_confirm(
            "Enforce moderate FP & pragmatic DDD principles (domain-named modules, small pure functions, no ceremony)?",
            default=True,
            step=step,
        )
        core_inst = prompter.ask_text(
            "Core behavioral instruction for the model",
            default=DEFAULT_CORE_INSTRUCTION,
            step=step,
        )
        extra_raw = prompter.ask_text(
            "Any extra standing rules (semicolon-separated, optional)", default="", step=step
        )
        extra_rules = [r.strip() for r in extra_raw.split(";") if r.strip()]
        metrics_on = prompter.ask_confirm(
            "Gather light workflow metrics (durations, retries, 20-40% context fill, tool calls) to propose improvements?",
            default=True,
            step=step,
        )

        tools_cfg = ToolsConfig(
            clock_enabled=clock_on,
            calculator_enabled=calc_on,
            librarian_mode=lib_mode,  # type: ignore[arg-type]
            external_librarian_url=ext_url,
            core_instruction=core_inst,
            enforce_moderate_fp_ddd=fp_ddd_on,
            extra_rules=extra_rules,
        )
        researcher_cfg = ResearcherConfig(enabled=research_on, profession=research_prof)
        metrics_cfg = MetricsConfig(
            enabled=metrics_on,
            context_target_low=preset.context_target[0],
            context_target_high=preset.context_target[1],
            context_flag=preset.context_flag,
        )
        return {
            "tools": tools_cfg.model_dump(mode="json"),
            "researcher": researcher_cfg.model_dump(mode="json"),
            "metrics": metrics_cfg.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def review_and_apply_node(state: OnboardingState) -> OnboardingState:
        step = "review_and_apply"
        assert_prerequisites(state, step)
        prompter.show_panel("Step 9/9 — Review & Apply", STEP_EXPLANATIONS[step])

        cfg = VanillaConfig(
            onboarded=True,
            user=UserProfile.model_validate(state["user_profile"]),
            environment=EnvironmentProfile.model_validate(state["environment"]),
            hardware=HardwareProfile.model_validate(state["hardware"]),
            project=ProjectConfig.model_validate(state["project"]),
            lanes=[LaneConfig.model_validate(x) for x in state["lanes"]],
            weekly_routine=WeeklyRoutineConfig.model_validate(state["weekly_routine"]),
            tools=ToolsConfig.model_validate(state["tools"]),
            researcher=ResearcherConfig.model_validate(state.get("researcher") or {}),
            accountant=AccountantConfig.model_validate(state.get("accountant") or {}),
            metrics=MetricsConfig.model_validate(state["metrics"]),
        )

        summary = [
            f"Primary CLI: {cfg.user.primary_agent.value} (enabled: {', '.join(a.value for a in cfg.user.enabled_agents)}, auto-failover: {'ON' if cfg.user.auto_failover else 'OFF'})",
            f"Project: {cfg.project.name} ({cfg.project.project_type.value}) at {cfg.project.path}",
            f"Lanes ({len(cfg.lanes)}): {', '.join(ln.name for ln in cfg.lanes) or 'none'}",
            f"Budget & Accountant: {cfg.accountant.currency} {cfg.accountant.monthly_budget:,.2f}/mo (fixed subs: {cfg.accountant.currency} {cfg.accountant.fixed_monthly_total():,.2f}/mo)",
            f"Weekly 4-step routine: {'ON (' + cfg.weekly_routine.day_of_week + f' {cfg.weekly_routine.hour:02d}:{cfg.weekly_routine.minute:02d})' if cfg.weekly_routine.enabled else 'OFF'}",
            f"Four pillars: Librarian ({cfg.tools.librarian_mode}), Researcher ({'ON: ' + cfg.researcher.profession if cfg.researcher.enabled else 'OFF'}), Accountant, Coordinator",
            f"Tools: clock={cfg.tools.clock_enabled}, calculator={cfg.tools.calculator_enabled} | FP/DDD={cfg.tools.enforce_moderate_fp_ddd}",
            f'Core instruction: "{cfg.tools.core_instruction}"',
        ]
        prompter.show_info("\n".join(summary))

        confirm = prompter.ask_confirm(
            f"Save Vanilla configuration and generated files under {resolved_home}?",
            default=True,
            step=step,
        )
        if not confirm:
            return {"aborted": True, "current_step": step}

        saved_cfg = save_config(cfg, home=resolved_home)
        generated = apply_generated_files(cfg, home=resolved_home)

        # Write starter CI workflow directly into the project only if explicitly approved in Step 7
        if (state.get("github_cicd") or {}).get("write_starter_ci") and cfg.project:
            wf = Path(cfg.project.path) / ".github" / "workflows" / "ci.yml"
            wf.parent.mkdir(parents=True, exist_ok=True)
            if not wf.exists():
                wf.write_text(
                    render_github_ci_workflow(cfg.project.stack, cfg.project.default_branch),
                    encoding="utf-8",
                )
                generated.append(wf)

        # Build initial built-in Librarian index (project + any detected reference shelves like web-guidance)
        if cfg.tools.librarian_mode == "builtin" and cfg.project and Path(cfg.project.path).is_dir():
            lib = BuiltinLibrarian(
                Path(cfg.project.path),
                resolved_home / "librarian" / f"{cfg.project.name}.sqlite",
                preset=cfg.behavior_preset(),
            )
            try:
                stats = lib.refresh()
                prompter.show_info(
                    f"Librarian indexed {stats['indexed']} files and {stats['commits_indexed']} commits."
                )
            except Exception as exc:
                prompter.show_info(f"Librarian initial index skipped: {exc}")

        if cfg.tools.librarian_mode == "builtin":
            for s_name in cfg.tools.shelves:
                s_path = cfg.tools.resolve_shelf_path(s_name)
                if s_path:
                    try:
                        s_lib = BuiltinLibrarian(
                            s_path,
                            resolved_home / "librarian" / f"shelf-{s_name}.sqlite",
                            is_shelf=True,
                        )
                        s_stats = s_lib.refresh()
                        prompter.show_info(
                            f"Librarian shelf '{s_name}' indexed {s_stats['indexed']} reference files (queried on demand)."
                        )
                    except Exception:
                        pass

        return {
            "config_saved_path": str(saved_cfg),
            "applied_paths": [str(p) for p in generated],
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def _route_after_welcome(state: OnboardingState) -> str:
        return END if state.get("aborted") else "discover_environment"

    graph = StateGraph(OnboardingState)
    graph.add_node("welcome_and_overview", welcome_and_overview)
    graph.add_node("discover_environment", discover_environment_node)
    graph.add_node("discover_hardware", discover_hardware_node)
    graph.add_node("discover_objectives", discover_objectives_node)
    graph.add_node("provision_software", provision_software_node)
    graph.add_node("discover_project", discover_project_node)
    graph.add_node("setup_github_and_cicd", setup_github_and_cicd_node)
    graph.add_node("configure_lanes", configure_lanes_node)
    graph.add_node("configure_budget_and_accounting", configure_budget_and_accounting_node)
    graph.add_node("configure_weekly_routine", configure_weekly_routine_node)
    graph.add_node("configure_tools_and_rules", configure_tools_and_rules_node)
    graph.add_node("review_and_apply", review_and_apply_node)

    graph.add_edge(START, "welcome_and_overview")
    graph.add_conditional_edges(
        "welcome_and_overview",
        _route_after_welcome,
        {END: END, "discover_environment": "discover_environment"},
    )
    graph.add_edge("discover_environment", "discover_hardware")
    graph.add_edge("discover_hardware", "discover_objectives")
    graph.add_edge("discover_objectives", "provision_software")
    graph.add_edge("provision_software", "discover_project")
    graph.add_edge("discover_project", "setup_github_and_cicd")
    graph.add_edge("setup_github_and_cicd", "configure_lanes")
    graph.add_edge("configure_lanes", "configure_budget_and_accounting")
    graph.add_edge("configure_budget_and_accounting", "configure_weekly_routine")
    graph.add_edge("configure_weekly_routine", "configure_tools_and_rules")
    graph.add_edge("configure_tools_and_rules", "review_and_apply")
    graph.add_edge("review_and_apply", END)

    return graph.compile(checkpointer=checkpointer)


def run_onboarding(
    *,
    home: Path | None = None,
    prompter: Prompter | None = None,
    thread_id: str = "default",
    reset: bool = False,
    project_path_default: Path | None = None,
) -> OnboardingState:
    """Execute the strict 9-step LangGraph onboarding with SQLite checkpointing."""
    resolved_home = home or vanilla_home()
    resolved_home.mkdir(parents=True, exist_ok=True)
    ckpt_path = resolved_home / "onboarding.sqlite"
    if reset and ckpt_path.exists():
        ckpt_path.unlink()

    active_prompter = prompter or RichTerminalPrompter()
    con = sqlite3.connect(str(ckpt_path), check_same_thread=False)
    try:
        saver = SqliteSaver(con)
        app = build_onboarding_graph(
            active_prompter,
            home=resolved_home,
            checkpointer=saver,
            project_path_default=project_path_default,
        )
        run_cfg = {"configurable": {"thread_id": thread_id}}
        snapshot = app.get_state(run_cfg)
        initial_state: OnboardingState = dict(snapshot.values) if (snapshot and snapshot.values) else {}
        if initial_state.get("completed_steps") and not reset:
            done = initial_state["completed_steps"]
            if len(done) < len(ONBOARDING_STEPS):
                active_prompter.show_info(
                    f"Resuming onboarding from checkpoint ({len(done)}/{len(ONBOARDING_STEPS)} steps completed)."
                )
        final_state: OnboardingState = app.invoke(initial_state, config=run_cfg)
        if not final_state.get("aborted"):
            missing = validate_all_steps_completed(final_state)
            if missing:
                raise RuntimeError(f"Onboarding finished with missing steps: {', '.join(missing)}")
        return final_state
    finally:
        con.close()


def format_onboarding_steps_table(completed: list[str] | None = None) -> Table:
    done = set(completed or [])
    table = Table(title=f"Vanilla LangGraph Onboarding Sequence ({len(ONBOARDING_STEPS)} Strict Steps)")
    table.add_column("#", justify="right", style="cyan")
    table.add_column("Step", style="bold")
    table.add_column("Status")
    for idx, name in enumerate(ONBOARDING_STEPS, start=1):
        status = "[green]done[/green]" if name in done else "[dim]pending[/dim]"
        table.add_row(str(idx), name, status)
    return table
