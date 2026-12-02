"""Two-phase LangGraph onboarding state machine (14 strict, non-skippable steps).

Phase 1 (Steps 1-3 — strictly NON-AGENTIC questionnaire, zero LLM calls):
  1. profile_and_level       — Name/alias, about you, age, experience level (noob | normal | pro)
  2. choose_primary_agent    — Primary agent (claude | gemini), second agent now/later, auto-failover
  3. connect_credentials     — Guided Anthropic/Google login or API key (continue with 1, add 2nd later)

Phase 2 (Steps 4-14 — AI-SUPERPOWERED conversational onboarding, level-adapted to noob/normal/pro):
  4. welcome_and_overview    -> 14. review_and_apply

Every node enforces prerequisites via `assert_prerequisites` and persists checkpoints in SQLite
(`~/.vanilla/onboarding.sqlite`) so no step can ever be skipped.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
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
    ExperienceLevel,
    HardwareProfile,
    LaneConfig,
    LocalRunnersConfig,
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
from vanilla.credentials import credential_guide, detect_provider_credentials, save_api_key
from vanilla.discovery import discover_environment, discover_hardware, inspect_repository
from vanilla.installer import HardwareTier, build_install_plan, execute_install_plan
from vanilla.local_runners import (
    compute_optimal_runner_plan,
    inspect_docker_status,
    local_runners_config_from_plan,
)
from vanilla.onboarding.explainer import answer_onboarding_question, step_blurb
from vanilla.onboarding.state import (
    ONBOARDING_STEPS,
    PHASE1_NON_AGENTIC_STEPS,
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
    def ask_text(self, label: str, default: str = "", *, step: str = "", secret: bool = False) -> str: ...
    def ask_choice(self, label: str, choices: list[str], default: str, *, step: str = "") -> str: ...
    def ask_confirm(self, label: str, default: bool = True, *, step: str = "") -> bool: ...


class RichTerminalPrompter:
    """Interactive terminal prompter.

    Phase 1 (Steps 1-3) is strictly non-agentic (uses offline glossary only for `?`).
    Phase 2 (Steps 4-14) unlocks live conversational Q&A via the user's connected AI.
    """

    def __init__(
        self,
        console: Console | None = None,
        *,
        preferred_agent: AgentName = AgentName.CLAUDE,
        experience_level: ExperienceLevel = ExperienceLevel.NORMAL,
        allow_llm_qa: bool = True,
    ):
        self.console = console or Console()
        self.preferred_agent = preferred_agent
        self.experience_level = experience_level
        self.allow_llm_qa = allow_llm_qa
        self.ai_unlocked = False

    def show_panel(self, title: str, body: str) -> None:
        self.console.print(Panel(body, title=f"[bold cyan]{title}[/bold cyan]", expand=False))

    def show_info(self, text: str) -> None:
        self.console.print(text)

    def _maybe_answer_question(self, raw: str, step: str) -> bool:
        stripped = raw.strip()
        if stripped.startswith("?"):
            q = stripped[1:].strip() or "Explain this step simply."
            use_ai = self.allow_llm_qa and self.ai_unlocked and (step not in PHASE1_NON_AGENTIC_STEPS)
            ans = answer_onboarding_question(
                step,
                q,
                preferred_agent=self.preferred_agent,
                level=self.experience_level,
                allow_llm=use_ai,
            )
            self.console.print(Panel(ans, title="[yellow]Answer[/yellow]", expand=False))
            return True
        return False

    def ask_text(self, label: str, default: str = "", *, step: str = "", secret: bool = False) -> str:
        hint = " [dim](? to ask)[/dim]" if not secret else ""
        while True:
            val = Prompt.ask(f"{label}{hint}", default=default, password=secret)
            if not secret and self._maybe_answer_question(val, step):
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
    """Accepts computed defaults automatically while strictly executing all 14 graph nodes."""

    def __init__(self, overrides: dict[str, Any] | None = None):
        self.overrides = overrides or {}
        self.messages: list[str] = []

    def show_panel(self, title: str, body: str) -> None:
        self.messages.append(f"[{title}]\n{body}")

    def show_info(self, text: str) -> None:
        self.messages.append(text)

    def ask_text(self, label: str, default: str = "", *, step: str = "", secret: bool = False) -> str:
        return str(self.overrides.get(label, default))

    def ask_choice(self, label: str, choices: list[str], default: str, *, step: str = "") -> str:
        val = str(self.overrides.get(label, default))
        return val if val in choices else default

    def ask_confirm(self, label: str, default: bool = True, *, step: str = "") -> bool:
        val = self.overrides.get(label, default)
        return bool(val)


def _level_of(state: OnboardingState) -> ExperienceLevel:
    raw = (state.get("user_profile") or {}).get("experience_level", "normal")
    try:
        return ExperienceLevel(raw)
    except ValueError:
        return ExperienceLevel.NORMAL


def _default_lanes(project_path: Path, hw: HardwareProfile, agent: AgentName) -> list[LaneConfig]:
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
    """Build and compile Vanilla's 2-phase, 14-step non-skippable LangGraph workflow."""
    resolved_home = home or vanilla_home()

    # =========================================================================
    # PHASE 1 (Steps 1-3): NON-AGENTIC QUESTIONNAIRE — ZERO LLM CALLS
    # =========================================================================

    def profile_and_level_node(state: OnboardingState) -> OnboardingState:
        step = "profile_and_level"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        prompter.show_panel("Step 1/14 [Setup] — About You", step_blurb(step, ExperienceLevel.NOOB))

        name = prompter.ask_text("Your name or alias", default="", step=step)
        about = prompter.ask_text(
            "A little about you (e.g. doctor, student, founder, hobbyist)", default="", step=step
        )
        age_raw = prompter.ask_text("Your age (optional — press Enter to skip)", default="", step=step)
        age: int | None = int(age_raw) if age_raw.isdigit() and 5 <= int(age_raw) <= 120 else None
        level_str = prompter.ask_choice(
            "Your software dev experience (switchable anytime via `vanilla level`)",
            ["noob", "normal", "pro"],
            default="normal",
            step=step,
        )
        level = ExperienceLevel(level_str)
        if isinstance(prompter, RichTerminalPrompter):
            prompter.experience_level = level

        profile = UserProfile(
            owner_name=name,
            about=about,
            age=age,
            experience_level=level,
            plain_language=(level != ExperienceLevel.PRO),
        )
        return {
            "ai_unlocked": False,
            "user_profile": profile.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def choose_primary_agent_node(state: OnboardingState) -> OnboardingState:
        step = "choose_primary_agent"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        level = _level_of(state)
        prompter.show_panel("Step 2/14 [Setup] — Choose Primary AI", step_blurb(step, level))

        primary_str = prompter.ask_choice(
            "Primary AI agent", ["claude", "gemini"], default="claude", step=step
        )
        primary = AgentName(primary_str)
        secondary = AgentName.GEMINI if primary == AgentName.CLAUDE else AgentName.CLAUDE

        setup_second = prompter.ask_confirm(
            f"Also connect {secondary.value.title()} now (for instant switching / failover)? (No = add later)",
            default=False,
            step=step,
        )
        enabled = [primary, secondary] if setup_second else [primary]
        auto_failover = (
            prompter.ask_confirm(
                "Auto-switch lanes to the second AI if the first hits a usage limit?",
                default=True,
                step=step,
            )
            if setup_second
            else True
        )

        profile = UserProfile.model_validate(state["user_profile"])
        profile.primary_agent = primary
        profile.enabled_agents = enabled
        profile.auto_failover = auto_failover

        if isinstance(prompter, RichTerminalPrompter):
            prompter.preferred_agent = primary

        return {
            "user_profile": profile.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def connect_credentials_node(state: OnboardingState) -> OnboardingState:
        step = "connect_credentials"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        level = _level_of(state)
        profile = UserProfile.model_validate(state["user_profile"])
        prompter.show_panel("Step 3/14 [Setup] — Connect AI Credentials", step_blurb(step, level))

        cred_summary: dict[str, dict[str, Any]] = {}
        connected_any = False

        for provider in profile.enabled_agents:
            st = detect_provider_credentials(provider, home=resolved_home)
            if st.connected:
                prompter.show_info(f"  [OK] {provider.value.title()}: {st.detail}")
                connected_any = True
                cred_summary[provider.value] = {"connected": True, "method": st.method}
                continue

            prompter.show_info(f"\n{provider.value.title()} is not connected yet.\n{credential_guide(provider, level)}")
            choice = prompter.ask_choice(
                f"{provider.value.title()} setup",
                ["paste-key", "already-signed-in", "later"],
                default="later",
                step=step,
            )
            if choice == "paste-key":
                key = prompter.ask_text(
                    f"Paste your {provider.value.title()} API key (stored only in ~/.vanilla/.env)",
                    default="",
                    step=step,
                    secret=True,
                )
                if key:
                    save_api_key(provider, key, home=resolved_home)
                    prompter.show_info(f"  [OK] {provider.value.title()} API key saved privately.")
                    connected_any = True
                    cred_summary[provider.value] = {"connected": True, "method": "api_key"}
                else:
                    cred_summary[provider.value] = {"connected": False, "method": "skipped"}
            elif choice == "already-signed-in":
                recheck = detect_provider_credentials(provider, home=resolved_home)
                connected_any = connected_any or recheck.connected
                cred_summary[provider.value] = {
                    "connected": recheck.connected,
                    "method": recheck.method,
                }
            else:
                prompter.show_info(
                    f"  [LATER] You can connect {provider.value.title()} anytime with `vanilla auth`."
                )
                cred_summary[provider.value] = {"connected": False, "method": "later"}

        if isinstance(prompter, RichTerminalPrompter):
            prompter.ai_unlocked = connected_any

        if connected_any:
            prompter.show_info("AI superpower unlocked! Switching to conversational onboarding.")
        else:
            prompter.show_info("Continuing in offline questionnaire mode (connect an AI anytime via `vanilla auth`).")

        return {
            "ai_unlocked": connected_any,
            "credentials": cred_summary,
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    # =========================================================================
    # PHASE 2 (Steps 4-14): AI-SUPERPOWERED CONVERSATIONAL ONBOARDING
    # =========================================================================

    def welcome_and_overview_node(state: OnboardingState) -> OnboardingState:
        step = "welcome_and_overview"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        level = _level_of(state)
        profile = UserProfile.model_validate(state["user_profile"])
        greeting = f"Hi {profile.owner_name}! " if profile.owner_name else ""
        prompter.show_panel(
            f"Step 4/14 — How Vanilla Works ({level.value} mode)",
            greeting + step_blurb(step, level),
        )
        raw_obj = prompter.ask_text(
            "What do you want to build or achieve first? (comma-separated)",
            default="build reliable software, keep docs clean, avoid bugs",
            step=step,
        )
        autonomy = prompter.ask_text(
            "What should always wait for your explicit OK?",
            default="releases, deleting data, spending money, buying domains",
            step=step,
        )
        profile.objectives = [o.strip() for o in raw_obj.split(",") if o.strip()]
        profile.autonomy_notes = autonomy
        ack = prompter.ask_confirm("Ready to scan your computer?", default=True, step=step)
        if not ack:
            return {"aborted": True, "current_step": step}
        return {
            "user_profile": profile.model_dump(mode="json"),
            "overview_acknowledged": True,
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def discover_environment_node(state: OnboardingState) -> OnboardingState:
        step = "discover_environment"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        level = _level_of(state)
        prompter.show_panel("Step 5/14 — Environment Discovery", step_blurb(step, level))
        env = discover_environment()
        lines = [
            f"OS: {env.os_name} {env.os_release}" + (" (WSL)" if env.is_wsl else ""),
            f"Shell: {env.shell} | Python: {env.python_version}",
            "Tools: "
            + ", ".join(
                f"{k}={'OK' if v.installed else 'missing'}" for k, v in env.tools.items()
            ),
        ]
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
        level = _level_of(state)
        prompter.show_panel("Step 6/14 — Hardware Discovery & Librarian Benchmark", step_blurb(step, level))
        hw = discover_hardware(project_path_default or Path.cwd(), run_benchmark=True)
        gpu_txt = (
            ", ".join(
                f"{g.name}" + (f" ({g.vram_mb} MB)" if g.vram_mb else "") for g in hw.gpus
            )
            if hw.gpus
            else "none (CPU mode)"
        )
        bench_lines = ""
        if hw.benchmark:
            b = hw.benchmark
            bench_lines = (
                f"\nBenchmark: FTS5 {b.fts5_query_ms:.2f} ms/query | "
                f"Vectors ({b.vector_backend}) {b.vectors_per_sec:,} vec/s ({b.vector_rank_ms:.1f} ms/2k) | "
                f"Disk {b.disk_io_mb_s:.0f} MB/s\n"
                f"Optimal Librarian profile: {b.recommended_profile.value} — {b.rationale}"
            )
        docker_st = inspect_docker_status()
        runner_plan = compute_optimal_runner_plan(
            hw,
            docker_installed=docker_st.installed,
            docker_daemon_running=docker_st.daemon_running,
        )
        runner_line = (
            f"\nLocal Docker GHA Runners: {runner_plan.recommended_count} runner(s) "
            f"({runner_plan.cpus_per_runner:.1f} CPUs / {runner_plan.memory_gb_per_runner:.0f} GB RAM each, "
            f"Docker={'OK' if docker_st.installed else 'missing -> will offer install'})"
            if runner_plan.feasible
            else f"\nLocal Docker GHA Runners: 0 ({runner_plan.reason})"
        )
        prompter.show_info(
            f"CPU: {hw.cpu_model} ({hw.cpu_physical_cores}C/{hw.cpu_logical_cores}T)\n"
            f"RAM: {hw.ram_available_gb:.1f}/{hw.ram_total_gb:.1f} GB free | Disk: {hw.disk_free_gb:.1f}/{hw.disk_total_gb:.1f} GB free\n"
            f"GPU: {gpu_txt}\n"
            f"Safe sizing: up to {hw.recommended_max_lanes} lane(s), {hw.recommended_test_workers} test worker(s)/lane."
            f"{bench_lines}{runner_line}"
        )
        return {
            "hardware": hw.model_dump(mode="json"),
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def provision_software_node(state: OnboardingState) -> OnboardingState:
        step = "provision_software"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        level = _level_of(state)
        prompter.show_panel("Step 7/14 — Reliable Software Setup", step_blurb(step, level))

        env = EnvironmentProfile.model_validate(state["environment"])
        hw = HardwareProfile.model_validate(state["hardware"])
        user = UserProfile.model_validate(state["user_profile"])

        probe = build_install_plan(env, hw, desired_agents=user.enabled_agents)
        gpu_opt: bool | None = None
        if hw.recommended_librarian_profile.value == "hybrid-gpu-full" or probe.hardware_tier == HardwareTier.GPU_WORKSTATION:
            # Swiss-clock excellence: default ON when benchmark certifies hardware-accelerated GPU Librarian
            default_gpu = hw.recommended_librarian_profile.value == "hybrid-gpu-full"
            gpu_opt = prompter.ask_confirm(
                "Benchmark verified GPU acceleration — include hardware-accelerated Hybrid Librarian (recommended for best token savings & quality)?",
                default=default_gpu,
                step=step,
            )
        plan = build_install_plan(
            env, hw, desired_agents=user.enabled_agents, include_gpu_librarian=gpu_opt
        )
        lines = [f"Tier: {plan.hardware_tier.value} | Package manager: {plan.package_manager}"]
        for act in plan.actions:
            tag = "OK" if act.already_installed else f"INSTALL ({act.version_spec})"
            lines.append(f"  - {act.component:20s}: {tag}")
        prompter.show_info("\n".join(lines))

        applied: list[dict[str, Any]] = []
        if plan.pending_actions:
            run_now = prompter.ask_confirm(
                f"Install {len(plan.pending_actions)} missing tool(s) now? (No = run `vanilla setup --apply` later)",
                default=False,
                step=step,
            )
            if run_now:
                for r in execute_install_plan(plan, dry_run=False):
                    applied.append({"component": r.component, "ok": r.ok, "skipped": r.skipped})

        return {
            "install_plan": {
                "hardware_tier": plan.hardware_tier.value,
                "package_manager": plan.package_manager,
                "cuda_wheel_tag": plan.cuda_wheel_tag,
                "pending_count": len(plan.pending_actions),
                "results": applied,
            },
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def discover_project_node(state: OnboardingState) -> OnboardingState:
        step = "discover_project"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        level = _level_of(state)
        prompter.show_panel("Step 8/14 — First Project", step_blurb(step, level))

        default_path = str((project_path_default or Path.cwd()).resolve())
        raw_path = prompter.ask_text("Project folder path", default=default_path, step=step)
        proj_path = Path(raw_path).expanduser().resolve()
        insp = inspect_repository(proj_path)
        prompter.show_info(
            f"Found: {insp.code_lines:,} lines ({insp.code_files} files), stack={', '.join(insp.stack) or 'new'}, "
            f"suggested={insp.suggested_type.value}."
        )
        proj_name = prompter.ask_text("Project name", default=proj_path.name, step=step)
        ptype_str = prompter.ask_choice(
            "Project type", [p.value for p in ProjectType], default=insp.suggested_type.value, step=step
        )
        ptype = ProjectType(ptype_str)
        default_branch = prompter.ask_text("Working branch", default=insp.current_branch or "main", step=step)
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
        level = _level_of(state)
        prompter.show_panel("Step 9/14 — GitHub & CI/CD", step_blurb(step, level))

        proj = ProjectConfig.model_validate(state["project"])
        gh_logged_in = False
        gh_account = ""
        if os.environ.get("VANILLA_SKIP_GH") != "1":
            try:
                proc = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True, timeout=10)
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
            prompter.show_info(
                f"GitHub: signed in ({gh_account or 'OK'}).\n"
                "Safety default: When creating a new GitHub repo, always start private "
                "(`gh repo create <name> --private`) so private data or unfinished work is never exposed accidentally."
            )
        else:
            prompter.show_info(
                "GitHub not signed in: create a free account at https://github.com/signup, then run `gh auth login`.\n"
                "Safety default: Always create new project repos as PRIVATE (`gh repo create <name> --private`) until you explicitly choose to publish."
            )

        proj_path = Path(proj.path)
        existing_ci = list((proj_path / ".github" / "workflows").glob("*.y*ml")) if proj_path.is_dir() else []
        write_ci = False
        if not existing_ci:
            write_ci = prompter.ask_confirm("Create a starter `.github/workflows/ci.yml`?", default=False, step=step)

        hw = HardwareProfile.model_validate(state["hardware"])
        docker_st = inspect_docker_status()
        runner_plan = compute_optimal_runner_plan(
            hw,
            docker_installed=docker_st.installed,
            docker_daemon_running=docker_st.daemon_running,
        )
        use_local_runners = False
        if runner_plan.feasible:
            use_local_runners = prompter.ask_confirm(
                f"Enable {runner_plan.recommended_count} hardware-sized local Docker GitHub Actions runner(s) "
                f"({runner_plan.cpus_per_runner:.1f} CPUs / {runner_plan.memory_gb_per_runner:.0f} GB RAM each, auto-throttled when gaming)?",
                default=True,
                step=step,
            )
        local_runners_cfg = local_runners_config_from_plan(runner_plan, enabled=use_local_runners)

        return {
            "github_cicd": {
                "gh_logged_in": gh_logged_in,
                "gh_account": gh_account,
                "existing_workflows": [p.name for p in existing_ci],
                "write_starter_ci": write_ci,
                "local_runners": local_runners_cfg.model_dump(mode="json"),
            },
            "current_step": step,
            "completed_steps": mark_completed(state, step),
        }

    def configure_lanes_node(state: OnboardingState) -> OnboardingState:
        step = "configure_lanes"
        if step in (state.get("completed_steps") or []):
            return state
        assert_prerequisites(state, step)
        level = _level_of(state)
        prompter.show_panel("Step 10/14 — Build Lanes", step_blurb(step, level))

        hw = HardwareProfile.model_validate(state["hardware"])
        proj = ProjectConfig.model_validate(state["project"])
        user = UserProfile.model_validate(state["user_profile"])
        lanes = _default_lanes(Path(proj.path), hw, user.primary_agent)

        while True:
            prompter.show_info(
                "Lanes: "
                + (", ".join(f"{ln.name} ({ln.weight})" for ln in lanes) or "none")
            )
            action = prompter.ask_choice("Lanes action", ["accept", "add", "remove"], default="accept", step=step)
            if action == "accept":
                break
            if action == "add":
                name = prompter.ask_text("New lane name (e.g. docs, mobile, bugfix)", default="custom", step=step)
                if any(x.name == name for x in lanes):
                    continue
                weight = prompter.ask_choice(
                    "Lane weight", ["primary", "secondary", "accessory", "custom"], default="custom", step=step
                )
                folder = prompter.ask_text(
                    "Lane folder",
                    default=str(Path(proj.path).parent / f"{Path(proj.path).name}-{name}"),
                    step=step,
                )
                queue = prompter.ask_text("Queue file", default=f"docs/build-queue-{name}.md", step=step)
                lane_agent = prompter.ask_choice(
                    "Lane AI CLI", ["claude", "gemini"], default=user.primary_agent.value, step=step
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
            elif action == "remove" and lanes:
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
        level = _level_of(state)
        prompter.show_panel("Step 11/14 — Budget & Accountant", step_blurb(step, level))

        user = UserProfile.model_validate(state["user_profile"])
        currency = prompter.ask_choice("Currency", ["USD", "EUR", "GBP"], default="USD", step=step)
        budget_raw = prompter.ask_text(f"Monthly budget ({currency})", default="150", step=step)
        try:
            monthly_budget = max(0.0, float(budget_raw))
        except ValueError:
            monthly_budget = 150.0

        subs: list[SubscriptionEntry] = []
        for ag, default_cost in ((AgentName.CLAUDE, "100"), (AgentName.GEMINI, "20")):
            if ag in user.enabled_agents:
                raw_c = prompter.ask_text(
                    f"{ag.value.title()} monthly subscription ({currency}, 0 if free/API)",
                    default=default_cost,
                    step=step,
                )
                try:
                    val = max(0.0, float(raw_c))
                except ValueError:
                    val = float(default_cost)
                if val > 0:
                    subs.append(
                        SubscriptionEntry(
                            name=f"{ag.value.title()} Subscription",
                            provider=ag.value,
                            monthly_cost=val,
                        )
                    )

        default_self_hosted = bool(((state.get("github_cicd") or {}).get("local_runners") or {}).get("enabled", False))
        self_hosted = prompter.ask_confirm(
            "Use self-hosted GitHub Actions runners ($0/min)?",
            default=default_self_hosted,
            step=step,
        )
        acct = AccountantConfig(
            enabled=True,
            currency=currency,
            monthly_budget=monthly_budget,
            subscriptions=subs,
            github_included_actions_minutes=0 if self_hosted else 2000,
            self_hosted_runners=self_hosted,
        )
        prompter.show_info(
            f"Estimate: {currency} {acct.fixed_monthly_total():,.2f}/mo fixed vs {currency} {monthly_budget:,.2f}/mo budget."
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
        level = _level_of(state)
        user = UserProfile.model_validate(state["user_profile"])
        prompter.show_panel("Step 12/14 — 5-Step Weekly Routine", step_blurb(step, level))

        enabled = prompter.ask_confirm("Enable the weekly 5-step routine?", default=True, step=step)
        if not enabled:
            routine = WeeklyRoutineConfig(
                enabled=False,
                head_librarian_enabled=False,
                research_enabled=False,
                accountant_enabled=False,
                ceo_enabled=False,
                site_check_enabled=False,
            )
        else:
            day = prompter.ask_choice(
                "Day of week",
                ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
                default="friday",
                step=step,
            )
            hour_str = prompter.ask_text("Start hour (0-23)", default="7", step=step)
            hour = int(hour_str) if hour_str.isdigit() and 0 <= int(hour_str) <= 23 else 7
            raw_topics = prompter.ask_text("Extra weekly research topics (comma-separated, optional)", default="", step=step)
            extra_topics = [t.strip() for t in raw_topics.split(",") if t.strip()]
            routine = WeeklyRoutineConfig(
                enabled=True,
                day_of_week=day,  # type: ignore[arg-type]
                hour=hour,
                minute=0,
                head_librarian_enabled=True,
                head_librarian_agent=user.primary_agent,
                research_enabled=True,
                research_extra_topics=extra_topics,
                accountant_enabled=True,
                ceo_enabled=True,
                site_check_enabled=True,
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
        level = _level_of(state)
        proj = ProjectConfig.model_validate(state["project"])
        preset = preset_for(proj.project_type)
        prompter.show_panel("Step 13/14 — Tools & Rules", step_blurb(step, level))

        clock_on = prompter.ask_confirm("Enable Clock & Calculator MCP tools?", default=True, step=step)
        research_prof = prompter.ask_choice(
            "Primary research domain",
            ["software", "medical", "science", "engineering", "legal", "finance", "general"],
            default="software",
            step=step,
        )
        lib_mode = prompter.ask_choice("Librarian mode", ["builtin", "external", "disabled"], default="builtin", step=step)
        fp_ddd_on = prompter.ask_confirm("Enforce moderate FP & pragmatic DDD + OpenSpec + PR simplify/review?", default=True, step=step)
        core_inst = prompter.ask_text("Core honesty instruction", default=DEFAULT_CORE_INSTRUCTION, step=step)

        tools_cfg = ToolsConfig(
            clock_enabled=clock_on,
            calculator_enabled=clock_on,
            librarian_mode=lib_mode,  # type: ignore[arg-type]
            core_instruction=core_inst,
            enforce_moderate_fp_ddd=fp_ddd_on,
        )
        researcher_cfg = ResearcherConfig(enabled=True, profession=research_prof)
        metrics_cfg = MetricsConfig(
            enabled=True,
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
        level = _level_of(state)
        prompter.show_panel("Step 14/14 — Review & Apply", step_blurb(step, level))

        local_runners_data = (state.get("github_cicd") or {}).get("local_runners") or {}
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
            local_runners=LocalRunnersConfig.model_validate(local_runners_data),
        )
        prompter.show_info(
            f"Level: {cfg.user.experience_level.value} | Primary AI: {cfg.user.primary_agent.value} "
            f"(enabled: {', '.join(a.value for a in cfg.user.enabled_agents)})\n"
            f"Project: {cfg.project.name} ({cfg.project.project_type.value}) | Lanes: {', '.join(ln.name for ln in cfg.lanes) or 'none'}\n"
            f"Budget: {cfg.accountant.currency} {cfg.accountant.monthly_budget:,.2f}/mo | "
            f"Weekly 5-step routine: {'ON (' + cfg.weekly_routine.day_of_week + ')' if cfg.weekly_routine.enabled else 'OFF'}"
        )

        if not prompter.ask_confirm(f"Save config & generated files under {resolved_home}?", default=True, step=step):
            return {"aborted": True, "current_step": step}

        saved_cfg = save_config(cfg, home=resolved_home)
        generated = apply_generated_files(cfg, home=resolved_home)

        if (state.get("github_cicd") or {}).get("write_starter_ci") and cfg.project:
            wf = Path(cfg.project.path) / ".github" / "workflows" / "ci.yml"
            wf.parent.mkdir(parents=True, exist_ok=True)
            if not wf.exists():
                wf.write_text(
                    render_github_ci_workflow(
                        cfg.project.stack,
                        cfg.project.default_branch,
                        self_hosted_labels=cfg.local_runners.labels if cfg.local_runners.enabled else None,
                    ),
                    encoding="utf-8",
                )
                generated.append(wf)

        if cfg.tools.keeps_builtin_index and cfg.project and Path(cfg.project.path).is_dir():
            db = cfg.librarian_db_path(home=resolved_home)
            if db is not None:
                lib = BuiltinLibrarian(
                    Path(cfg.project.path),
                    db,
                    preset=cfg.behavior_preset(),
                )
                try:
                    lib.refresh()
                except Exception:
                    pass
            for s_name in cfg.tools.shelves:
                s_path = cfg.tools.resolve_shelf_path(s_name)
                if s_path:
                    try:
                        BuiltinLibrarian(
                            s_path,
                            resolved_home / "librarian" / f"shelf-{s_name}.sqlite",
                            is_shelf=True,
                        ).refresh()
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
    graph.add_node("profile_and_level", profile_and_level_node)
    graph.add_node("choose_primary_agent", choose_primary_agent_node)
    graph.add_node("connect_credentials", connect_credentials_node)
    graph.add_node("welcome_and_overview", welcome_and_overview_node)
    graph.add_node("discover_environment", discover_environment_node)
    graph.add_node("discover_hardware", discover_hardware_node)
    graph.add_node("provision_software", provision_software_node)
    graph.add_node("discover_project", discover_project_node)
    graph.add_node("setup_github_and_cicd", setup_github_and_cicd_node)
    graph.add_node("configure_lanes", configure_lanes_node)
    graph.add_node("configure_budget_and_accounting", configure_budget_and_accounting_node)
    graph.add_node("configure_weekly_routine", configure_weekly_routine_node)
    graph.add_node("configure_tools_and_rules", configure_tools_and_rules_node)
    graph.add_node("review_and_apply", review_and_apply_node)

    graph.add_edge(START, "profile_and_level")
    graph.add_edge("profile_and_level", "choose_primary_agent")
    graph.add_edge("choose_primary_agent", "connect_credentials")
    graph.add_edge("connect_credentials", "welcome_and_overview")
    graph.add_conditional_edges(
        "welcome_and_overview",
        _route_after_welcome,
        {END: END, "discover_environment": "discover_environment"},
    )
    graph.add_edge("discover_environment", "discover_hardware")
    graph.add_edge("discover_hardware", "provision_software")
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
    """Execute the strict 2-phase, 14-step LangGraph onboarding with SQLite checkpointing."""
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
                    f"Resuming onboarding from checkpoint ({len(done)}/{len(ONBOARDING_STEPS)} steps done)."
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
    table = Table(title=f"Vanilla 2-Phase LangGraph Onboarding ({len(ONBOARDING_STEPS)} Strict Steps)")
    table.add_column("#", justify="right", style="cyan")
    table.add_column("Phase")
    table.add_column("Step", style="bold")
    table.add_column("Status")
    for idx, name in enumerate(ONBOARDING_STEPS, start=1):
        phase = "1: Setup" if name in PHASE1_NON_AGENTIC_STEPS else "2: AI-Assisted"
        status = "[green]done[/green]" if name in done else "[dim]pending[/dim]"
        table.add_row(str(idx), phase, name, status)
    return table
