"""Vanilla CLI — Personal AI Factory Harness for Claude Code and Gemini CLI."""

from __future__ import annotations

import json
import time
from pathlib import Path
from platform import system as platform_system
from typing import Literal

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from vanilla import __version__
from vanilla.accountant import (
    build_accounting_summary,
    log_allowance,
    log_expense,
    render_accounting_markdown,
)
from vanilla.agents.registry import detect_installed_agents, get_backend
from vanilla.benchmark import format_benchmark_summary, run_librarian_benchmark
from vanilla.config import (
    AgentName,
    ExperienceLevel,
    LaneConfig,
    LibrarianProfile,
    ProjectConfig,
    ProjectType,
    SubscriptionEntry,
    VanillaConfig,
    load_config,
    preset_for,
    save_config,
    vanilla_home,
)
from vanilla.context_manager import (
    check_live_folder_context,
    evaluate_context_load,
    save_handoff_capsule,
)
from vanilla.coordinator import save_coordinator_state, start_coordinator
from vanilla.credentials import (
    credential_guide,
    detect_provider_credentials,
    save_agent_github_token,
    save_api_key,
)
from vanilla.delivery import (
    ReadinessItem,
    apply_main_protection,
    install_lane_push_guards,
    phase0_readiness,
    readiness_ok,
)
from vanilla.design_canvas import (
    MockupSpec,
    detect_animation_sequence,
    read_mockup_feedback,
    recommend_design_sites,
    render_kanban_board_html,
    start_canvas_server,
    start_html_file_server,
    write_mockup_artifact,
)
from vanilla.discovery import discover_environment, discover_hardware, inspect_repository
from vanilla.factory_runner import run_factory_go, save_project_blueprint
from vanilla.installer import build_install_plan, execute_install_plan, merge_mcp_into_settings
from vanilla.lanes import check_lane_alerts, lane_status, run_lane
from vanilla.launcher import (
    StartCheck,
    check_core_tools,
    create_desktop_shortcut,
    ensure_docker_running,
    install_missing,
    is_dev_mode,
    set_dev_mode,
)
from vanilla.local_runners import (
    compute_optimal_runner_plan,
    decide_ci_routing,
    inspect_docker_status,
    is_image_pinned,
    local_runners_config_from_plan,
    probe_github_actions_quota,
    render_hourly_runner_schedule,
    resolve_image_digest,
    run_hourly_resource_check,
    run_runner_feedback_loop,
    sizing_plan_to_dict,
    sync_runners_with_throttle,
    write_runners_compose,
)
from vanilla.managed_librarian import checkout_dir as managed_librarian_checkout
from vanilla.managed_librarian import collection_name as managed_collection_name
from vanilla.managed_librarian import default_repo_url as default_librarian_repo_url
from vanilla.managed_librarian import ensure_server_running as ensure_librarian_server_running
from vanilla.managed_librarian import install as install_managed_librarian
from vanilla.managed_librarian import is_installed as managed_librarian_installed
from vanilla.metrics import metrics_db_path, scan_claude_project_sessions, summarize_metrics
from vanilla.observer import (
    add_improvement,
    list_improvements,
    observe_workflow,
    update_improvement_status,
)
from vanilla.onboarding.explainer import CONCEPT_GLOSSARY, lookup_concept
from vanilla.ops import inspect_production_ops, run_maintenance_check, setup_ops_service
from vanilla.researcher import ResearchDomain, build_research_strategy, run_research
from vanilla.resource_monitor import (
    diagnose_system_issues,
    evaluate_throttle,
    sample_system_resources,
    set_manual_pause,
    snapshot_to_dict,
)
from vanilla.routines import (
    render_schedule_instructions,
    run_head_librarian,
    run_site_check,
    run_weekly_accountant,
    run_weekly_ceo,
    run_weekly_research,
)
from vanilla.safety import evaluate_pre_push, install_git_safety_hooks, scan_for_secrets_and_pii
from vanilla.skills_manager import (
    list_builtin_skills,
    render_active_skills_block,
    route_skills_for_task,
    search_skill_marketplaces,
)
from vanilla.studio import (
    create_openspec_handoff,
    list_coordinator_inbox,
    notes_model_for,
    start_studio,
    update_inbox_ticket,
)
from vanilla.system_check import run_weekly_system_check
from vanilla.templates import (
    apply_generated_files,
    render_queue_template,
    resolve_mcp_stdio_command,
)
from vanilla.tools.calculator import calculate
from vanilla.tools.clock import clock_diff, clock_now
from vanilla.tools.external_librarian import describe_librarian
from vanilla.tools.external_librarian import reset_caches as reset_librarian_caches
from vanilla.tools.librarian import BuiltinLibrarian
from vanilla.updater import (
    RESTART_EXIT_CODE,
    UpdateStatus,
    apply_update,
    check_for_update,
    install_root,
)

app = typer.Typer(
    name="vanilla",
    help="Vanilla — Personal AI factory harness for Claude Code, Gemini CLI & Antigravity.",
    no_args_is_help=True,
)
projects_app = typer.Typer(help="Manage multiple GitHub repos/projects (isolated Librarian DB, lanes, Studio & inbox per project).")
lanes_app = typer.Typer(help="Manage and run parallel build lanes (add, remove, list, run, watch).")
coord_app = typer.Typer(help="Interactive Coordinator session & state management.")
routine_app = typer.Typer(help="5-step weekly routine: Head Librarian -> Researcher -> Accountant -> CEO -> Site Check.")
account_app = typer.Typer(help="The Accountant: budgets, subscriptions, Actions minutes, token costs & allowances.")
ops_app = typer.Typer(help="Production Ops Autopilot: CI, Dependabot, Sentry, Resend, and Domain/HTTPS setup.")
studio_app = typer.Typer(help="Vanilla Studio (Home Page): explore ideas, blueprints, Kanban board & OpenSpec handoffs.")
design_app = typer.Typer(help="Visual Design Canvas: <=3 inspiration sites, 01/02/03 animations & Figma-style browser mockups.")
skills_app = typer.Typer(help="Dynamic skill router (`software-engineer` always loaded) & Anthropic/Google marketplace search.")
context_app = typer.Typer(help="20%-40% context window auto-manager and seamless fresh-window handoff capsules.")
mcp_app = typer.Typer(help="Run Vanilla's MCP server (`--profile core` saves ~70% context tokens).")
tools_app = typer.Typer(help="Direct terminal access to Clock, Calculator, and Librarian.")
safety_app = typer.Typer(help="Secret & PII Leak Guard: scan & block leaked API keys, passwords, emails & medical PII.")
resources_app = typer.Typer(help="Resource Monitor, Auto-Throttle (Gaming Mode) & Task-Manager diagnostics.")
runners_app = typer.Typer(help="Local Docker GitHub Actions runners: sizing, cloud-first fallback router & auto-throttle.")
improve_app = typer.Typer(help="User improvement requests and autonomous observer proposals.")
delivery_app = typer.Typer(help="Delivery ground rules: protect the main branch, limit what agents can push.")

app.add_typer(projects_app, name="projects", rich_help_panel="Everyday Cockpit")
app.add_typer(design_app, name="design", rich_help_panel="Design, Safety & Hardware")
app.add_typer(safety_app, name="safety", rich_help_panel="Design, Safety & Hardware")
app.add_typer(resources_app, name="resources", rich_help_panel="Design, Safety & Hardware")
app.add_typer(runners_app, name="runners", rich_help_panel="Design, Safety & Hardware")
app.add_typer(studio_app, name="studio", rich_help_panel="Advanced / Automation")
app.add_typer(lanes_app, name="lanes", rich_help_panel="Advanced / Automation")
app.add_typer(coord_app, name="coordinator", rich_help_panel="Advanced / Automation")
app.add_typer(routine_app, name="routine", rich_help_panel="Advanced / Automation")
app.add_typer(account_app, name="account", rich_help_panel="Advanced / Automation")
app.add_typer(ops_app, name="ops", rich_help_panel="Advanced / Automation")
app.add_typer(delivery_app, name="delivery", rich_help_panel="Advanced / Automation")
app.add_typer(skills_app, name="skills", rich_help_panel="Advanced / Automation")
app.add_typer(context_app, name="context", rich_help_panel="Advanced / Automation")
app.add_typer(mcp_app, name="mcp", rich_help_panel="Advanced / Automation")
app.add_typer(tools_app, name="tools", rich_help_panel="Advanced / Automation")
app.add_typer(improve_app, name="improve", rich_help_panel="Advanced / Automation")

console = Console()


@app.command("dash", rich_help_panel="Everyday Cockpit")
def cmd_dash() -> None:
    """Instant 1-screen terminal cockpit: AI agent, lanes, PC auto-throttle, CI target & next step."""
    cfg = load_config()
    if not cfg.onboarded:
        console.print(
            Panel(
                "Vanilla isn't set up yet.\n\n"
                "  1. Run [bold cyan]vanilla onboard[/bold cyan] (2-phase guided setup)\n"
                "  2. Need plain-English help? Run [bold cyan]vanilla explain[/bold cyan]",
                title="[bold cyan]Vanilla Cockpit[/bold cyan]",
                expand=False,
            )
        )
        return

    anchor = Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else Path.cwd()
    snap = sample_system_resources(cfg.resource_guard, disk_path=anchor)
    throttle = evaluate_throttle(snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers)
    inbox_pending = len(list_coordinator_inbox(status="pending", cfg=cfg))

    open_total = 0
    done_total = 0
    for ln in cfg.lanes:
        st = lane_status(cfg, ln)
        open_total += int(st["open_count"])
        done_total += int(st["done_count"])

    th_color = "green" if throttle.state == "full_speed" else ("yellow" if throttle.state == "throttled" else "red")
    gpu_txt = (
        f"{snap.gpus[0].name} {snap.gpus[0].utilization_pct:.0f}% util"
        + (f" ({snap.gpus[0].temperature_c}°C)" if snap.gpus[0].temperature_c is not None else "")
        if snap.gpus
        else "CPU-only"
    )
    next_cmd = (
        "vanilla go"
        if open_total > 0
        else ("vanilla coordinator start" if inbox_pending > 0 else "vanilla home")
    )

    total_projects = len(cfg.projects)
    proj_badge = (
        f"{cfg.project.name} ({cfg.project.project_type.value})"
        + (f" [{total_projects} projects — `vanilla projects list`]" if total_projects > 1 else "")
        if cfg.project
        else "none"
    )
    console.print(
        Panel(
            f"[bold]Owner:[/bold] {cfg.user.owner_name or 'You'} ([cyan]{cfg.user.experience_level.value}[/cyan] mode)  •  "
            f"[bold]AI:[/bold] {cfg.user.primary_agent.value} (failover={'ON' if cfg.user.auto_failover else 'OFF'})\n"
            f"[bold]Project:[/bold] {proj_badge}  •  "
            f"[bold]Librarian:[/bold] {cfg.hardware.recommended_librarian_profile.value}\n"
            f"[bold]Work:[/bold] {open_total} queued lane task(s) | {done_total} shipped | {inbox_pending} Studio OpenSpec ticket(s)\n"
            f"[bold]PC Guard:[/bold] [{th_color}]{throttle.state.upper()}[/{th_color}] — "
            f"CPU {snap.cpu_pct:.0f}% | RAM {snap.ram_available_gb:.1f}/{snap.ram_total_gb:.0f} GB free | {gpu_txt}\n"
            f"[bold]CI Routing:[/bold] {cfg.local_runners.routing_mode} (reset day: {cfg.local_runners.billing_reset_day or 'auto'})  •  "
            f"[bold]Budget:[/bold] {cfg.accountant.currency} {cfg.accountant.monthly_budget:,.0f}/mo\n"
            f"[bold]Suggested next:[/bold] [bold green]{next_cmd}[/bold green]  |  "
            "Everyday commands: `vanilla home`, `vanilla go`, `vanilla top`, `vanilla switch`, `vanilla explain`",
            title="[bold cyan]Vanilla Terminal Cockpit[/bold cyan]",
            expand=False,
        )
    )


def _stdin_is_interactive() -> bool:
    """True only when a person is at a real terminal (both ends: Windows reports the null device as a TTY)."""
    import sys

    return bool(sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty())


MANAGED_LIBRARIAN_OFFER = (
    "This computer can run the GPU Librarian, which finds the right code much more often than keyword search.\n"
    "It needs about 5 GB of downloads and uses roughly 5 to 6 GB of memory while it is searching.\n"
    "Keyword search keeps working either way."
)


def _install_managed_librarian(cfg: VanillaConfig) -> bool:
    """Download, configure and start the GPU Librarian on this computer; switch Vanilla to use it."""
    repo_url = cfg.managed_librarian.repo_url or default_librarian_repo_url(install_root())
    console.print("Downloading and installing the Librarian. This can take several minutes…")
    result = install_managed_librarian(cfg, repo_url=repo_url)
    if not result.ok:
        console.print(f"[red]{result.detail}[/red]")
        console.print("Nothing else was changed: keyword search keeps answering.")
        return False
    cfg.managed_librarian.enabled = True
    cfg.tools.librarian_mode = "external"
    cfg.tools.external_librarian_repo = managed_collection_name(cfg)
    save_config(cfg)
    reset_librarian_caches()
    console.print(f"[green]{result.detail}[/green]")
    _state, sentence = ensure_librarian_server_running(cfg)
    console.print(f"Librarian: {sentence}")
    return True


def _update_managed_librarian() -> None:
    """Bring the managed Librarian forward too, by the same fast-forward-only rule as Vanilla itself."""
    if not managed_librarian_installed():
        return
    root = managed_librarian_checkout()
    status = check_for_update(root)
    if status.update_available:
        result = apply_update(root)
        console.print(f"Librarian: {result.detail}" + (" Restart it to use the new version." if result.updated else ""))
    elif status.state == "local_changes":
        console.print(f"[yellow]Librarian: {status.detail}[/yellow]")


def _print_update_status(status: UpdateStatus) -> None:
    if status.update_available:
        console.print(f"[bold yellow]{status.detail}[/bold yellow]  (yours: {status.current} → latest: {status.latest})")
        for subject in status.changes:
            console.print(f"  • {subject}")
        if status.behind > len(status.changes):
            console.print(f"  … and {status.behind - len(status.changes)} more")
    elif status.state == "up_to_date":
        console.print(f"[green]{status.detail}[/green] [dim]({status.current})[/dim]")
    elif status.state == "local_changes":
        console.print(f"[yellow]{status.detail}[/yellow]")
    else:
        console.print(f"[dim]{status.detail}[/dim]")


@app.command("update", rich_help_panel="Everyday Cockpit")
def cmd_update(
    check: bool = typer.Option(False, "--check", help="Only look for an update; install nothing."),
) -> None:
    """Get the latest Vanilla from GitHub. Only ever moves forward to the published version; never touches your projects."""
    status = check_for_update()
    _print_update_status(status)
    if check:
        return
    if status.update_available:
        result = apply_update()
        if not result.updated:
            console.print(f"[red]{result.detail}[/red]")
            raise typer.Exit(code=1)
        console.print(f"[green]{result.detail}[/green]")
    _update_managed_librarian()


@app.command("start", rich_help_panel="Everyday Cockpit")
def cmd_start(
    no_update_check: bool = typer.Option(False, "--no-update-check", help="Skip looking for a newer Vanilla."),
    no_docker: bool = typer.Option(False, "--no-docker", help="Do not start Docker."),
) -> None:
    """What the desktop shortcut runs: look for an update, get this computer ready, open the cockpit."""
    import subprocess
    import sys

    cfg = load_config()
    console.print(f"[bold cyan]Vanilla[/bold cyan] {__version__}")
    if is_dev_mode():
        console.print("[dim]Developer mode is on (`vanilla shortcut --no-dev` turns it off).[/dim]")

    # 1. Is there a newer Vanilla? Nothing is installed unless the person types `update`.
    if cfg.launcher.check_updates and not no_update_check:
        status = check_for_update()
        _print_update_status(status)
        if status.update_available:
            if _stdin_is_interactive():
                answer = typer.prompt(
                    "Type update and press Enter to install it now, or just press Enter to skip",
                    default="",
                    show_default=False,
                )
                if answer.strip().lower() in ("update", "u", "y", "yes"):
                    result = apply_update()
                    if result.updated:
                        console.print(f"[green]{result.detail}[/green] Restarting with the new version…")
                        raise typer.Exit(code=RESTART_EXIT_CODE)
                    console.print(f"[red]{result.detail}[/red]")
            else:
                console.print("Run `vanilla update` to install it.")

    # 2. Is everything Vanilla needs here? Docker is started in the background when it is installed.
    checks = [
        *check_core_tools(cfg),
        ensure_docker_running(start=cfg.launcher.start_docker and not no_docker),
    ]
    badges = {
        "ok": "[green]ready[/green]",
        "starting": "[yellow]starting[/yellow]",
        "optional": "[dim]not running[/dim]",
        "missing": "[red]missing[/red]",
    }
    if cfg.managed_librarian.enabled and cfg.managed_librarian.autostart:
        lib_state, lib_sentence = ensure_librarian_server_running(cfg)
        checks.append(StartCheck("Librarian", lib_state, lib_sentence))
    table = Table(show_header=False, box=None, padding=(0, 1))
    for item in checks:
        table.add_row(item.name, badges[item.state], item.detail + (f"  →  {item.fix}" if item.fix else ""))
    console.print(table)

    # 2a. Something Vanilla cannot work without is missing: offer to install it, with the vendor's own installer.
    installable = [c for c in checks if c.state == "missing" and c.install]
    if installable:
        names = ", ".join(c.name for c in installable)
        if _stdin_is_interactive():
            if typer.confirm(f"Missing: {names}. Install now?", default=True):
                for name, ok in install_missing(checks):
                    console.print(f"  {name}: " + ("[green]installed[/green]" if ok else "[red]could not be installed[/red]"))
                if any(c.name == "git" for c in installable) and platform_system() == "Darwin":
                    console.print("A window opened to install Apple's tools. When it finishes, open Vanilla again.")
        else:
            console.print(f"Missing: {names}. Open Vanilla from its shortcut to install them, or run `vanilla setup --apply`.")

    # 2b. Offer the GPU Librarian once, on a computer whose hardware was measured as able to run it.
    if (
        cfg.onboarded
        and cfg.managed_librarian.enabled is None
        and cfg.hardware.recommended_librarian_profile == LibrarianProfile.HYBRID_GPU_FULL
        and _stdin_is_interactive()
    ):
        console.print(MANAGED_LIBRARIAN_OFFER)
        if typer.confirm("Install it now?", default=False):
            _install_managed_librarian(cfg)
        else:
            cfg.managed_librarian.enabled = False
            save_config(cfg)
            console.print("Not installed. You can do it later with `vanilla tools librarian install`.")

    # 3. First time on this computer: guided setup.
    if not cfg.onboarded:
        if _stdin_is_interactive():
            console.print("[bold]First time here — let's set Vanilla up.[/bold]")
            subprocess.run([sys.executable, "-m", "vanilla.cli", "onboard"], check=False)
        else:
            console.print("Vanilla is not set up yet. Run `vanilla onboard`.")

    # 4. The cockpit.
    cmd_dash()


@app.command("shortcut", rich_help_panel="Advanced / Automation")
def cmd_shortcut(
    dev: bool | None = typer.Option(
        None,
        "--dev/--no-dev",
        help="Developer mode: when Vanilla fails to start, the shortcut offers to open Claude on Vanilla's own code. "
        "Off unless turned on; meant for whoever maintains Vanilla, not for everyday users.",
    ),
) -> None:
    """Put a Vanilla shortcut on the Desktop: double-click it to check for updates, start Docker and open the cockpit."""
    root = install_root()
    if root is None:
        console.print(
            "[red]This copy of Vanilla was not installed with `git clone`, so a shortcut cannot point at it.[/red]"
        )
        raise typer.Exit(code=1)
    if dev is not None:
        set_dev_mode(dev)
    path = create_desktop_shortcut(root)
    console.print(f"[green]Shortcut created:[/green] {path}")
    console.print("Double-click it to open Vanilla. It is safe to delete; run `vanilla shortcut` to make it again.")
    if is_dev_mode():
        console.print(
            "[yellow]Developer mode is on:[/yellow] if Vanilla fails to start, the shortcut offers to open Claude on "
            "Vanilla's own code. Changes made that way stop this copy from updating itself until they are published "
            "or undone. Turn it off with `vanilla shortcut --no-dev`."
        )


@app.command("home", rich_help_panel="Everyday Cockpit")
def cmd_home(
    topic: str = typer.Option("", "--topic", "-t", help="Optional starting idea or question."),
    resume: bool = typer.Option(
        False, "--resume", "-r", help="Seamlessly resume from the latest <=80-line Studio handoff capsule in a fresh window."
    ),
    agent: AgentName | None = typer.Option(None, "--agent", help="claude or gemini (default: primary)."),
    model: str = typer.Option(
        "", "--model", "-m", help="Override cloud model (default: configured notes model, e.g. sonnet)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print launch command without starting."),
) -> None:
    """Open Vanilla Studio — your creative Home Page terminal (keeps Coordinator clean in the background)."""
    cfg = load_config()
    code, cmd = start_studio(
        cfg, agent_override=agent, model_override=model, topic=topic, resume=resume, dry_run=dry_run
    )
    if dry_run:
        console.print(" ".join(cmd))
    raise typer.Exit(code=code)


@studio_app.command("model")
def cmd_studio_model(
    model: str = typer.Argument("", help="Cloud model for Studio & hand-off notes (e.g. sonnet, opus, gemini-2.5-flash)."),
    agent: AgentName | None = typer.Option(None, "--agent", help="Which agent's notes model to set (default: primary)."),
) -> None:
    """Show or change the cloud model used for Studio & hand-off notes (default: sonnet)."""
    cfg = load_config()
    target = agent or cfg.user.primary_agent
    if not model.strip():
        console.print(f"Studio notes model ({target.value}): [bold]{notes_model_for(cfg, target)}[/bold]")
        for name in AgentName:
            console.print(f"  {name.value}: {notes_model_for(cfg, name)}")
        return
    cfg.studio.notes_models[target.value] = model.strip()
    save_config(cfg)
    console.print(f"[green]Studio notes model ({target.value}) set to:[/green] {model.strip()}")


@studio_app.command("handoff")
def cmd_studio_handoff(
    slug: str = typer.Argument(..., help="Short OpenSpec change slug (e.g. 'dark-mode-toggle')."),
    title: str = typer.Argument(..., help="Plain-language title of the agreed feature/fix."),
    summary: str = typer.Option(..., "--summary", "-s", help="Why & goal in plain language."),
    task: list[str] = typer.Option([], "--task", "-t", help="Atomic 20%-40% task (repeat for multiple tasks)."),
    non_goal: list[str] = typer.Option([], "--non-goal", help="Optional guardrail / non-goal."),
    write_to_repo: bool = typer.Option(
        False, "--write-to-repo", help="Also write proposal.md & tasks.md directly into openspec/changes/<slug>/."
    ),
) -> None:
    """Compile an agreed idea into OpenSpec and drop it into the background Coordinator's inbox."""
    cfg = load_config()
    ticket = create_openspec_handoff(
        cfg,
        slug=slug,
        title=title,
        summary=summary,
        tasks=task or [f"Implement {title} with tests"],
        non_goals=non_goal,
        write_to_repo=write_to_repo,
    )
    console.print(f"[green]OpenSpec handoff queued for Coordinator:[/green] {ticket['id']}")
    console.print(f"  Proposal: {ticket['proposal_path']}")
    console.print(f"  Tasks:    {ticket['tasks_path']}")


@studio_app.command("blueprint")
def cmd_studio_blueprint(
    goal: str = typer.Option(..., "--goal", "-g", help="Main project goal in plain language."),
    desired: list[str] = typer.Option([], "--desired", "-d", help="Desired feature (repeat for each)."),
    mvp: list[str] = typer.Option([], "--mvp", "-m", help="Reasonable MVP feature to build now (repeat for each)."),
    mockup: list[str] = typer.Option([], "--mockup", help="Linked mockup slug (repeat for each)."),
) -> None:
    """Save the reconciled Goal -> Functionalities -> Reasonable MVP -> Mockups project blueprint."""
    cfg = load_config()
    name = cfg.project.name if cfg.project else "New Project"
    res = save_project_blueprint(
        project_name=name,
        goal=goal,
        desired_features=desired or mvp,
        mvp_features=mvp or desired,
        mockup_slugs=mockup,
        project_slug=cfg.project_slug(),
    )
    console.print(f"[green]Project blueprint saved:[/green] {res['markdown_path']}")
    console.print(
        f"  MVP features: {len(res['mvp_features'])} | Deferred: {len(res['deferred_features'])}"
    )


@studio_app.command("board")
def cmd_studio_board(
    serve: bool = typer.Option(False, "--serve", help="Serve the Kanban board locally and print a clickable URL."),
    port: int = typer.Option(0, "--port", help="Local port (0 = auto-pick a free port)."),
) -> None:
    """Generate (and optionally serve) the visual Roadmap & Kanban Board HTML."""
    cfg = load_config()
    board_path = render_kanban_board_html(cfg)
    console.print(f"[green]Kanban board ready:[/green] {board_path}")
    if serve:
        server, url, _thread = start_html_file_server(board_path, port=port)
        console.print(f"[bold cyan]Open Kanban Board in your browser:[/bold cyan] {url}")
        console.print("[dim]Press Ctrl+C when finished.[/dim]")
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.shutdown()
            console.print("[green]Kanban server stopped.[/green]")


@design_app.command("inspire")
def cmd_design_inspire(
    topic: str = typer.Argument("", help="Optional UI topic (e.g. dashboard, mobile, animation)."),
) -> None:
    """Show at most 3 curated UI inspiration sites (Dribbble + 2 topic-matched picks)."""
    sites = recommend_design_sites(topic)
    table = Table(title=f"UI Inspiration (Max 3 Sites){f' — {topic}' if topic else ''}")
    table.add_column("Site", style="bold cyan")
    table.add_column("URL")
    table.add_column("Best For")
    for s in sites:
        table.add_row(s["name"], s["url"], s["why"])
    console.print(table)


@design_app.command("mockup")
def cmd_design_mockup(
    slug: str = typer.Argument(..., help="Short mockup slug (e.g. 'home-dashboard')."),
    title: str = typer.Argument(..., help="Plain-language screen title."),
    goal: str = typer.Option(..., "--goal", "-g", help="What this screen should help the user do."),
    anim_dir: Path | None = typer.Option(
        None, "--anim-dir", help="Optional folder of numbered animation frames (01.png, 02.png, 03.png...)."
    ),
    motion: str = typer.Option("", "--motion", help="Plain-language description of desired animation motion/effects."),
    fps: int = typer.Option(4, "--fps", help="Preview frames per second (1-60)."),
    effect: str = typer.Option("fade", "--effect", help="Transition hint: none | fade | slide | zoom | spring"),
    serve: bool = typer.Option(
        False, "--serve", help="Start a local HTTP server and print a clickable browser link for Figma-style editing."
    ),
    port: int = typer.Option(0, "--port", help="Local port (0 = auto-pick a free port)."),
) -> None:
    """Create a Figma-style interactive HTML mockup (with optional 01/02/03 animation preview) and optionally serve it."""
    anim = None
    if anim_dir is not None:
        try:
            anim = detect_animation_sequence(
                anim_dir, motion_description=motion, fps=fps, effect=effect
            )
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc

    cfg = load_config()
    spec = MockupSpec(slug=slug, title=title, goal=goal, animation=anim)
    paths = write_mockup_artifact(spec, project_slug=cfg.project_slug())
    console.print(f"[green]Interactive mockup created:[/green] {paths['html']}")
    if anim:
        console.print(
            f"  Animation frames loaded: {len(anim.frames)} ({anim.fps} FPS, effect={anim.effect})"
        )
    if serve:
        server, url, _thread = start_canvas_server(Path(paths["dir"]), port=port)
        console.print(
            Panel(
                f"Click to open your interactive canvas:\n\n"
                f"  [bold cyan]{url}[/bold cyan]\n\n"
                "Take all the time you need to drag/resize blocks, draw, drop numbered pins, and write notes.\n"
                "Click [bold green]Save Feedback for Agent[/bold green] in the browser when ready, then press Ctrl+C here.",
                title="[bold]Vanilla Studio Visual Canvas[/bold]",
                expand=False,
            )
        )
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.shutdown()
            console.print("[green]Visual Canvas server stopped. Saved feedback is ready for your agent.[/green]")


@design_app.command("feedback")
def cmd_design_feedback(
    slug: str = typer.Argument(..., help="Mockup slug to inspect saved browser annotations for."),
) -> None:
    """Show the user's saved annotations, moved blocks, and reflection notes from a browser mockup."""
    cfg = load_config()
    fb = read_mockup_feedback(slug, project_slug=cfg.project_slug())
    console.print_json(json.dumps(fb))


# ------------------------------------------------------------------ projects (multi-repo)


@projects_app.command("list")
def cmd_projects_list() -> None:
    """List all registered projects (each gets its own isolated Librarian DB, lanes, Studio & inbox)."""
    cfg = load_config()
    projects = cfg.list_projects()
    if not projects:
        console.print("[dim]No projects registered yet. Run `vanilla projects add <path>` or `vanilla onboard`.[/dim]")
        return
    table = Table(title="Vanilla Projects (Isolated Per-Repo Libraries & Workspaces)")
    table.add_column("Active", justify="center")
    table.add_column("Name", style="bold cyan")
    table.add_column("Type")
    table.add_column("Lanes", justify="right")
    table.add_column("Librarian DB")
    table.add_column("Path")
    for p in projects:
        is_act = p.name == cfg.active_project
        db = cfg.librarian_db_path(p.name)
        db_state = "[green]indexed[/green]" if (db and db.exists()) else "[dim]not indexed[/dim]"
        table.add_row(
            "[bold green]*[/bold green]" if is_act else "",
            p.name,
            p.project_type.value,
            str(len(p.lanes)),
            f"{db.name if db else '-'} ({db_state})",
            p.path,
        )
    console.print(table)


@projects_app.command("add")
def cmd_projects_add(
    path: Path = typer.Argument(..., help="Path to the project/Git repository folder."),
    name: str | None = typer.Option(None, "--name", "-n", help="Project name (defaults to folder name)."),
    project_type: ProjectType | None = typer.Option(None, "--type", "-t", help="Override detected project type."),
    use: bool = typer.Option(True, "--use/--no-use", help="Switch active project to this one immediately."),
    index: bool = typer.Option(True, "--index/--no-index", help="Build its isolated Librarian SQLite index now."),
) -> None:
    """Register another GitHub repo/project with its own isolated Librarian library, lanes, Studio & inbox."""
    cfg = load_config()
    resolved = path.expanduser().resolve()
    if not resolved.is_dir():
        console.print(f"[red]Project folder does not exist: {resolved}[/red]")
        raise typer.Exit(code=1)

    insp = inspect_repository(resolved)
    proj_name = (name or resolved.name).strip()
    ptype = project_type or insp.suggested_type
    proj = ProjectConfig(
        name=proj_name,
        path=str(resolved),
        remote=insp.remote,
        default_branch=insp.current_branch or "main",
        release_branch="main",
        project_type=ptype,
        stack=insp.stack,
        coordinator_folder=str(resolved.parent / f"{resolved.name}-coordinator"),
    )
    default_lane = LaneConfig(
        name="primary",
        folder=str(resolved),
        queue_file="docs/build-queue.md",
        weight="primary",
        agent=cfg.user.primary_agent,
        test_workers=cfg.hardware.recommended_test_workers,
    )
    try:
        cfg.register_project(proj, lanes=[default_lane], activate=use)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    save_config(cfg)
    apply_generated_files(cfg)

    indexed_msg = ""
    if index and cfg.tools.librarian_mode == "builtin":
        db = cfg.librarian_db_path(proj.name)
        if db is not None:
            lib = BuiltinLibrarian(resolved, db, preset=preset_for(proj.project_type))
            stats = lib.refresh()
            indexed_msg = f" | Librarian indexed {stats['indexed']} file(s) -> {db.name}"

    console.print(
        f"[green]Registered project '{proj.name}'[/green] ({proj.project_type.value}, stack={', '.join(proj.stack) or 'new'})"
        f"{' [ACTIVE]' if use else ''}{indexed_msg}"
    )


@projects_app.command("use")
def cmd_projects_use(
    name: str = typer.Argument(..., help="Registered project name to switch to."),
) -> None:
    """Switch active project (loads its isolated Librarian DB, lanes, Studio mockups & Coordinator inbox)."""
    cfg = load_config()
    try:
        switched = cfg.use_project(name)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    save_config(cfg)
    apply_generated_files(cfg)
    db = cfg.librarian_db_path(switched.name)
    console.print(
        f"[green]Active project -> '{switched.name}'[/green] ({switched.project_type.value}) @ {switched.path}\n"
        f"  Isolated Librarian DB: {db}\n"
        f"  Lanes ({len(switched.lanes)}): {', '.join(ln.name for ln in switched.lanes) or 'none'}"
    )


@projects_app.command("remove")
def cmd_projects_remove(
    name: str = typer.Argument(..., help="Registered project name to unregister."),
    delete_index: bool = typer.Option(False, "--delete-index", help="Also delete its isolated Librarian SQLite file."),
) -> None:
    """Unregister a project from Vanilla (never deletes your source code folder)."""
    cfg = load_config()
    db_before = cfg.librarian_db_path(name)
    try:
        removed = cfg.remove_project(name)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    save_config(cfg)
    if cfg.project:
        apply_generated_files(cfg)
    if delete_index and db_before and db_before.exists():
        db_before.unlink(missing_ok=True)
    console.print(
        f"[green]Removed project '{removed.name}'[/green] (code folder left untouched: {removed.path}). "
        f"Active project: {cfg.active_project or '(none)'}"
    )


@projects_app.command("info")
def cmd_projects_info(
    name: str | None = typer.Argument(None, help="Project name (defaults to active project)."),
) -> None:
    """Show isolated paths, Librarian DB, lanes, and metadata for a project."""
    cfg = load_config()
    proj = cfg.get_project(name)
    if not proj:
        console.print("[red]Project not found or no active project configured.[/red]")
        raise typer.Exit(code=1)
    db = cfg.librarian_db_path(proj.name)
    sdir = cfg.project_state_dir(proj.name)
    console.print(
        Panel(
            f"Name: [bold]{proj.name}[/bold]{' [ACTIVE]' if proj.name == cfg.active_project else ''}\n"
            f"Path: {proj.path}\n"
            f"Remote: {proj.remote or '(local only)'} | Branch: {proj.default_branch}\n"
            f"Type: {proj.project_type.value} | Stack: {', '.join(proj.stack) or 'new'}\n"
            f"Lanes: {', '.join(ln.name for ln in proj.lanes) or 'none'}\n"
            f"Isolated Librarian DB: {db}\n"
            f"Isolated Studio & Inbox Dir: {sdir}",
            title="[bold cyan]Vanilla Project Info[/bold cyan]",
            expand=False,
        )
    )


@app.command("go", rich_help_panel="Everyday Cockpit")
def cmd_go(
    autopilot: bool = typer.Option(
        False,
        "--autopilot",
        help="Run end-to-end without pausing on minor choices (NOT RECOMMENDED; still never spends money or deletes data).",
    ),
    yes_autopilot: bool = typer.Option(
        False,
        "--yes-autopilot",
        help="Skip the interactive Autopilot warning confirmation (useful for scripts/CI).",
    ),
    max_items: int = typer.Option(30, "--max", help="Maximum queue items per lane."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview commands without launching agents."),
) -> None:
    """One-command factory launch: build queued lanes until an executive decision is needed (or finish on Autopilot)."""
    cfg = load_config()
    if autopilot and not yes_autopilot:
        console.print(
            Panel(
                "[bold yellow]Autopilot Mode (NOT RECOMMENDED)[/bold yellow]\n\n"
                "The Coordinator and lanes will make non-destructive product & UI decisions on their own,\n"
                "aiming for Swiss-clock reliability and a clean modern look by default, and notify you when done.\n"
                "Hard safety floor still active: agents will NEVER spend money, buy domains, delete data,\n"
                "or deploy silently to production.",
                title="[bold red]Confirm Autopilot[/bold red]",
                expand=False,
            )
        )
        if not typer.confirm("Continue in Autopilot mode?", default=False):
            console.print("[green]Cancelled. Run `vanilla go` without `--autopilot` for supervised mode.[/green]")
            raise typer.Exit(code=0)

    res = run_factory_go(
        cfg,
        autopilot=autopilot,
        max_items=max_items,
        dry_run=dry_run,
        log_fn=console.print,
    )
    console.print(f"[bold cyan]Factory report:[/bold cyan] {res['report_path']}")
    if res["pending_inbox_count"]:
        console.print(
            f"[yellow]Note:[/yellow] {res['pending_inbox_count']} Studio OpenSpec ticket(s) waiting in Coordinator inbox "
            "(run `vanilla coordinator inbox`)."
        )
    raise typer.Exit(code=res["exit_code"])


@safety_app.command("check")
def cmd_safety_check(
    path: Path | None = typer.Argument(None, help="Folder to scan (defaults to configured project or current directory)."),
    no_pii: bool = typer.Option(False, "--no-pii", help="Skip personal-email/phone/medical-PII checks (check hard secrets only)."),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Treat personal emails, phone numbers, and medical/patient PII warnings as blocking errors (recommended for git hooks).",
    ),
) -> None:
    """Scan a project for exposed API keys, passwords, private keys, `.env` files, emails, phones, and medical/personal data."""
    cfg = load_config()
    target = path or (Path(cfg.project.path) if cfg.project else Path.cwd())
    res = scan_for_secrets_and_pii(target, include_pii_warnings=not no_pii, strict=strict)
    if not res["findings"]:
        console.print(f"[green]Safety check clean:[/green] 0 leaks found across {res['scanned_files']} file(s) in {res['root']}.")
        return
    table = Table(title=f"Vanilla Secret & PII Leak Guard — {res['root']}")
    table.add_column("Severity", style="bold")
    table.add_column("Rule")
    table.add_column("Location")
    table.add_column("Action")
    for f in res["findings"]:
        sev_style = "[red]ERROR[/red]" if f["severity"] == "error" else "[yellow]WARN[/yellow]"
        table.add_row(sev_style, f["rule"], f"{f['path']}:{f['line']}", f["message"])
    console.print(table)
    if not res["ok"]:
        raise typer.Exit(code=2)


@safety_app.command("install-hook")
def cmd_safety_install_hook(
    path: Path | None = typer.Argument(None, help="Git repository path (defaults to configured project or current directory)."),
    strict: bool = typer.Option(True, "--strict/--no-strict", help="Block commits/pushes on personal emails, phones & medical PII too (default: on)."),
) -> None:
    """Install Git `pre-commit` and `pre-push` hooks that automatically block API keys, passwords, emails & medical/personal data."""
    cfg = load_config()
    target = path or (Path(cfg.project.path) if cfg.project else Path.cwd())
    try:
        hooks = install_git_safety_hooks(target, strict=strict)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print("[green]Installed Secret & PII Leak Guard Git hooks:[/green]")
    for h in hooks:
        console.print(f"  - {h}")


@safety_app.command("pre-push")
def cmd_safety_pre_push(
    path: Path | None = typer.Argument(None, help="Git repository path (defaults to the current directory)."),
) -> None:
    """Lane push guard, called by the Git `pre-push` hook. Reads the pushed refs from standard input."""
    import sys

    cfg = load_config()
    refusals = evaluate_pre_push(
        path or Path.cwd(),
        sys.stdin.read(),
        default_branch=cfg.project.default_branch if cfg.project else "main",
        gated_patterns=list(cfg.project.owner_gated_paths) if cfg.project else [],
    )
    if not refusals:
        return
    for reason in refusals:
        console.print(f"[red]Push stopped:[/red] {reason}")
    raise typer.Exit(code=2)


@app.command("benchmark", rich_help_panel="Design, Safety & Hardware")
def cmd_benchmark(
    save: bool = typer.Option(False, "--save", help="Save measured benchmark & optimal Librarian profile into `~/.vanilla/config.yaml`."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON benchmark output."),
) -> None:
    """Run the fast Swiss-clock hardware & Librarian feasibility benchmark (FTS5, vectors, GPU/CPU, disk I/O)."""
    cfg = load_config()
    anchor = Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else Path.cwd()
    hw = discover_hardware(anchor, run_benchmark=True)
    bench = hw.benchmark or run_librarian_benchmark(hw, work_anchor=vanilla_home())
    if save:
        cfg.hardware = hw
        save_config(cfg)
    if as_json:
        console.print_json(json.dumps(format_benchmark_summary(bench)))
        return
    table = Table(title="Vanilla Hardware & Librarian Feasibility Benchmark")
    table.add_column("Metric", style="bold cyan")
    table.add_column("Measured Result")
    table.add_row("CPU / RAM", f"{hw.cpu_model} ({hw.cpu_physical_cores}C/{hw.cpu_logical_cores}T) • {hw.ram_total_gb:.1f} GB RAM")
    table.add_row(
        "GPU",
        ", ".join(f"{g.name} ({g.vram_mb or '?'} MB)" for g in hw.gpus) if hw.gpus else "None (CPU)",
    )
    table.add_row("SQLite FTS5 Index / Query", f"{bench.fts5_index_ms:.2f} ms (200 chunks) • {bench.fts5_query_ms:.3f} ms/query")
    table.add_row(
        "Vector Scoring (384-dim)",
        f"{bench.vector_backend} • {bench.vectors_per_sec:,} vec/s ({bench.vector_rank_ms:.2f} ms / 2k chunks)",
    )
    table.add_row("Local Disk I/O", f"{bench.disk_io_mb_s:.1f} MB/s")
    table.add_row("Semantic Chunking Feasible", "[green]YES[/green]" if bench.semantic_chunking_feasible else "[yellow]NO (avoided for speed)[/yellow]")
    table.add_row("Dense Vectors Feasible", "[green]YES[/green]" if bench.dense_vectors_feasible else "[yellow]NO (avoided for speed)[/yellow]")
    table.add_row("Optimal Librarian Profile", f"[bold green]{bench.recommended_profile.value}[/bold green]")
    console.print(table)
    console.print(f"[bold]Decision:[/bold] {bench.rationale}")
    if save:
        console.print("[green]Saved benchmark results to `~/.vanilla/config.yaml`.[/green]")


def _render_resources_view(as_json: bool = False) -> None:
    cfg = load_config()
    anchor = Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else Path.cwd()
    snap = sample_system_resources(cfg.resource_guard, disk_path=anchor)
    decision = evaluate_throttle(
        snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers
    )
    issues = diagnose_system_issues(snap, cfg.resource_guard)
    if as_json:
        console.print_json(json.dumps(snapshot_to_dict(snap, decision, issues)))
        return

    badge = (
        "[bold green]FULL SPEED[/bold green]"
        if decision.state == "full_speed"
        else "[bold yellow]THROTTLED[/bold yellow]"
        if decision.state == "throttled"
        else "[bold red]STANDSTILL (USER PRIORITY)[/bold red]"
    )
    gpu_summary = (
        "; ".join(
            f"{g.name}: {g.utilization_pct:.0f}% util, {g.vram_used_mb}/{g.vram_total_mb} MB ({g.vram_used_pct:.0f}%)"
            + (f", {g.temperature_c}°C" if g.temperature_c is not None else "")
            for g in snap.gpus
        )
        if snap.gpus
        else "None / CPU-only"
    )
    console.print(
        Panel(
            f"Auto-Throttle State: {badge}\n"
            f"Workers allowed: {decision.recommended_workers} | GPU Librarian allowed: {'YES' if decision.allow_gpu_librarian else 'NO (yielded)'}\n"
            f"CPU: {snap.cpu_pct:.1f}% | RAM: {snap.ram_available_gb:.1f}/{snap.ram_total_gb:.1f} GB free ({snap.ram_used_pct:.0f}% used) | Swap: {snap.swap_used_pct:.0f}% | Disk free: {snap.disk_free_gb:.1f} GB\n"
            f"GPU: {gpu_summary}\n"
            f"Reason: {'; '.join(decision.reasons)}",
            title="[bold cyan]Vanilla Resource Monitor & Auto-Throttle[/bold cyan]",
            expand=False,
        )
    )

    if snap.top_ram_processes:
        ptable = Table(title="Top Processes (Task Manager Snapshot)")
        ptable.add_column("PID", justify="right")
        ptable.add_column("Process", style="bold")
        ptable.add_column("CPU %", justify="right")
        ptable.add_column("RAM (MB)", justify="right")
        ptable.add_column("Status")
        for p in snap.top_ram_processes[:6]:
            ptable.add_row(str(p.pid), p.name, f"{p.cpu_pct:.1f}", f"{p.ram_mb:.1f}", p.status)
        console.print(ptable)

    if issues:
        itable = Table(title="System Diagnostics & Flagged Issues")
        itable.add_column("Severity", style="bold")
        itable.add_column("Issue")
        itable.add_column("Details & Suggestion")
        for iss in issues:
            sev = (
                "[red]CRITICAL[/red]"
                if iss.severity == "critical"
                else "[yellow]WARN[/yellow]"
                if iss.severity == "warning"
                else "[cyan]INFO[/cyan]"
            )
            itable.add_row(sev, iss.title, f"{iss.detail} {iss.suggestion}")
        console.print(itable)
    else:
        console.print("[green]Diagnostics clean: no runaway processes, memory pressure, or thermal issues detected.[/green]")


@resources_app.command("status")
def cmd_resources_status(
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON snapshot."),
) -> None:
    """Show live CPU, RAM, GPU, Auto-Throttle state, top processes, and flagged PC issues."""
    _render_resources_view(as_json=as_json)


@app.command("top", rich_help_panel="Everyday Cockpit")
def cmd_top(
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON snapshot."),
) -> None:
    """Shortcut for `vanilla resources status` (built-in Task Manager + Auto-Throttle status)."""
    _render_resources_view(as_json=as_json)


@resources_app.command("diagnose")
def cmd_resources_diagnose() -> None:
    """Flag stuck/high-CPU processes, RAM pressure, GPU thermals, zombie processes & disk issues."""
    cfg = load_config()
    snap = sample_system_resources(cfg.resource_guard)
    issues = diagnose_system_issues(snap, cfg.resource_guard)
    if not issues:
        console.print("[green]No system issues flagged — your PC is running smoothly.[/green]")
        return
    for iss in issues:
        console.print(f"[{iss.severity.upper()}] {iss.title}: {iss.detail} -> {iss.suggestion}")


@resources_app.command("pause")
def cmd_resources_pause() -> None:
    """Instantly put all Vanilla background lanes, GPU usage & local Docker runners into Gaming/User-Priority Standstill."""
    p = set_manual_pause(True)
    cfg = load_config()
    if cfg.local_runners.enabled and cfg.local_runners.throttle_feedback_enabled:
        snap = sample_system_resources(cfg.resource_guard)
        dec = evaluate_throttle(snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers)
        sync_runners_with_throttle(cfg, dec)
    console.print(f"[yellow]Vanilla set to STANDSTILL (Gaming Mode ON).[/yellow] Marker: {p}")
    console.print("Run `vanilla resources resume` whenever you're done gaming.")


@resources_app.command("resume")
def cmd_resources_resume() -> None:
    """Resume normal Vanilla Auto-Throttle operation (lanes & local Docker runners) after manual pause."""
    set_manual_pause(False)
    cfg = load_config()
    if cfg.local_runners.enabled and cfg.local_runners.throttle_feedback_enabled:
        snap = sample_system_resources(cfg.resource_guard)
        dec = evaluate_throttle(snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers)
        sync_runners_with_throttle(cfg, dec)
    console.print("[green]Manual pause cleared — Vanilla lanes & local Docker runners may resume automatically.[/green]")


@runners_app.command("plan")
def cmd_runners_plan(
    save: bool = typer.Option(False, "--save", help="Save hardware-optimal runner sizing into `~/.vanilla/config.yaml` and write docker-compose.yml."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON plan."),
) -> None:
    """Compute hardware-optimal local Docker GitHub Actions runner count, CPU/RAM caps, and Docker status."""
    cfg = load_config()
    hw = discover_hardware(run_benchmark=False)
    docker_st = inspect_docker_status()
    plan = compute_optimal_runner_plan(
        hw,
        docker_installed=docker_st.installed,
        docker_daemon_running=docker_st.daemon_running,
    )
    if save:
        cfg.local_runners = local_runners_config_from_plan(plan, enabled=plan.feasible)
        if plan.feasible:
            cfg.accountant.self_hosted_runners = True
        save_config(cfg)
        if cfg.local_runners.enabled:
            write_runners_compose(cfg)

    if as_json:
        console.print_json(json.dumps(sizing_plan_to_dict(plan)))
        return

    table = Table(title="Vanilla Local Docker GitHub Actions Runner Plan")
    table.add_column("Setting", style="bold cyan")
    table.add_column("Value")
    table.add_row("Feasible on this host", "[green]YES[/green]" if plan.feasible else "[yellow]NO[/yellow]")
    table.add_row("Optimal runner count", str(plan.recommended_count))
    table.add_row("CPUs per runner", f"{plan.cpus_per_runner:.1f}")
    table.add_row("RAM limit per runner", f"{plan.memory_gb_per_runner:.1f} GB")
    table.add_row("Docker CLI / Daemon", f"CLI={'OK' if docker_st.installed else 'MISSING'} | Daemon={'RUNNING' if docker_st.daemon_running else 'stopped/offline'}")
    table.add_row("Managed Vanilla containers", str(len(docker_st.managed_containers)))
    console.print(table)
    console.print(f"[bold]Rationale:[/bold] {plan.reason}")
    if not docker_st.installed and plan.feasible:
        console.print("[yellow]Docker is not installed yet.[/yellow] Run `vanilla setup --apply` to install Docker automatically.")


@runners_app.command("generate")
def cmd_runners_generate() -> None:
    """Write `~/.vanilla/generated/runners/docker-compose.yml` from your hardware-sized runner config."""
    cfg = load_config()
    if cfg.local_runners.runner_count == 0:
        hw = discover_hardware(run_benchmark=False)
        plan = compute_optimal_runner_plan(hw)
        cfg.local_runners = local_runners_config_from_plan(plan, enabled=plan.feasible)
    out = write_runners_compose(cfg)
    console.print(f"[green]Local Docker runner compose file written:[/green] {out}")
    console.print("Export `GITHUB_RUNNER_TOKEN` and run: `docker compose -f " + str(out) + " up -d`")
    if not is_image_pinned(cfg.local_runners.docker_image):
        console.print(
            f"[yellow]The runner image `{cfg.local_runners.docker_image}` is a moving tag.[/yellow] "
            "Run `vanilla runners pin --pull` to lock it to an exact version."
        )


@runners_app.command("pin")
def cmd_runners_pin(
    pull: bool = typer.Option(False, "--pull", help="Download the image first if it is not on this computer yet."),
) -> None:
    """Lock the local runner image to an exact digest so the code that runs your CI cannot change silently."""
    cfg = load_config()
    image = cfg.local_runners.docker_image
    if is_image_pinned(image):
        console.print(f"[green]Already locked:[/green] {image}")
        return
    pinned = resolve_image_digest(image, pull=pull)
    if not pinned:
        console.print(
            f"[yellow]Could not read a digest for `{image}`.[/yellow] Docker must be running and the image "
            "must be downloaded — try `vanilla runners pin --pull`."
        )
        raise typer.Exit(code=1)
    cfg.local_runners.docker_image = pinned
    save_config(cfg)
    console.print(f"[green]Runner image locked:[/green] {pinned}")
    if cfg.local_runners.enabled:
        console.print(f"Compose file updated: {write_runners_compose(cfg)}")


@runners_app.command("sync")
def cmd_runners_sync(
    agentic: bool = typer.Option(
        True, "--agentic/--no-agentic", help="Trigger cheap model (Haiku / Flash-Lite) on high resource utilization."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview docker stop/start/update commands without executing."),
) -> None:
    """Run one Resource Monitor -> (High-Load Agentic Auto-Throttle) -> Docker Runners feedback cycle."""
    cfg = load_config()
    res = run_runner_feedback_loop(cfg, once=True, agentic=agentic, dry_run=dry_run, log_fn=console.print)
    console.print_json(json.dumps(res))


@runners_app.command("watch")
def cmd_runners_watch(
    every: int = typer.Option(15, "--every", help="Zero-token tripwire polling interval in seconds."),
    once: bool = typer.Option(False, "--once", help="Run one cycle and exit."),
    agentic: bool = typer.Option(
        True, "--agentic/--no-agentic", help="Trigger cheap model (Haiku / Flash-Lite) when high utilization occurs."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview commands without executing."),
) -> None:
    """Run the event-driven Resource Monitor <-> Local Docker Runners feedback loop (0 tokens when calm; cheap agentic throttle on high load)."""
    cfg = load_config()
    console.print(
        f"[bold cyan]Starting event-driven Resource Monitor <-> Local Docker Runners feedback loop[/bold cyan] "
        f"(tripwire every {every}s, agentic={'ON' if agentic else 'OFF'}, Ctrl+C to stop)..."
    )
    try:
        run_runner_feedback_loop(
            cfg, once=once, every_sec=every, agentic=agentic, dry_run=dry_run, log_fn=console.print
        )
    except KeyboardInterrupt:
        console.print("[green]Runner auto-throttle feedback loop stopped.[/green]")


@runners_app.command("hourly")
def cmd_runners_hourly(
    skip_agent: bool = typer.Option(False, "--skip-agent", help="Run deterministic telemetry + docker stop/start sync only (0 AI tokens)."),
    force_ai: bool = typer.Option(False, "--force-ai", help="Invoke the cheap model (Claude Haiku / Gemini Flash-Lite) even when quiet."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview container disable/re-enable actions without executing."),
    agent: AgentName | None = typer.Option(None, "--agent", help="Override agent (claude -> Haiku, gemini -> Flash-Lite)."),
) -> None:
    """Once-per-hour check: disable/re-enable Docker runners to privilege gaming/PC use + cheap-model triage (Haiku / Flash-Lite)."""
    cfg = load_config()
    res = run_hourly_resource_check(
        cfg,
        skip_agent=skip_agent,
        force_ai=force_ai,
        dry_run=dry_run,
        agent_override=agent,
    )
    console.print(
        f"[green]Hourly check complete:[/green] state={res['state'].upper()} | "
        f"actions={len(res['actions'])} | diagnostics={res['diagnostics_count']} | "
        f"cheap_model={res['cheap_model']} (invoked={res['ai_invoked']})"
    )
    console.print(f"  Report: {res['report_path']}")


@runners_app.command("schedule")
def cmd_runners_schedule() -> None:
    """Print copy-paste hourly cron, systemd timer, and Windows Task Scheduler commands for `vanilla runners hourly`."""
    cfg = load_config()
    info = render_hourly_runner_schedule(cfg)
    console.print(
        Panel(
            f"Interval: every {info['interval_min']} min | Cheap triage models: {info['cheap_models']}\n\n"
            f"[bold]Cron (Linux/macOS/WSL):[/bold]\n{info['cron']}\n\n"
            f"[bold]systemd user timer:[/bold]\n{info['systemd_timer']}\n"
            f"[bold]Windows PowerShell:[/bold]\n{info['windows_powershell']}",
            title="[bold cyan]Hourly Resource & Runner Auto-Throttle Schedule[/bold cyan]",
            expand=False,
        )
    )


@runners_app.command("route")
def cmd_runners_route(
    apply: bool = typer.Option(False, "--apply", help="Apply routing decision (stop local runners while on cloud gift, or start on local fallback)."),
    reset_day: int | None = typer.Option(None, "--reset-day", help="Save your GitHub monthly billing reset day (1-31)."),
    allow_overage: bool | None = typer.Option(None, "--allow-overage/--no-overage", help="Allow paid GitHub overage minutes before falling back locally."),
    mode: Literal["cloud_first_local_fallback", "local_always", "cloud_only"] | None = typer.Option(
        None, "--mode", help="Set CI routing mode."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview docker stop/start commands without executing."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON routing report."),
) -> None:
    """Check live GitHub Actions quota & decide Cloud Gift vs Local Docker Fallback (zero hardcoded cap lock-in)."""
    cfg = load_config()
    changed = False
    if reset_day is not None:
        cfg.local_runners.billing_reset_day = max(1, min(31, reset_day))
        changed = True
    if allow_overage is not None:
        cfg.local_runners.allow_paid_github_overage = allow_overage
        changed = True
    if mode is not None:
        cfg.local_runners.routing_mode = mode
        changed = True
    if changed:
        save_config(cfg)

    quota = probe_github_actions_quota(cfg)
    routing = decide_ci_routing(cfg, quota)

    sync_res: dict[str, object] | None = None
    if apply:
        if not routing.should_local_runners_be_active:
            from vanilla.resource_monitor import ThrottleDecision

            idle_stop = ThrottleDecision(
                state="standstill",
                recommended_workers=0,
                allow_gpu_librarian=True,
                low_priority=False,
                reasons=["Using GitHub's free cloud allowance — stopping local Docker runners to keep PC at 0% CI load."],
            )
            sync_res = sync_runners_with_throttle(cfg, idle_stop, dry_run=dry_run)
        else:
            snap = sample_system_resources(cfg.resource_guard)
            dec = evaluate_throttle(snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers)
            sync_res = sync_runners_with_throttle(cfg, dec, dry_run=dry_run)

    payload = {
        "routing_mode": cfg.local_runners.routing_mode,
        "quota_probe": quota.__dict__,
        "decision": routing.__dict__,
        "sync": sync_res,
    }
    if as_json:
        console.print_json(json.dumps(payload))
        return

    badge = "[bold green]CLOUD (GitHub Free Gift)[/bold green]" if routing.target == "cloud" else "[bold yellow]LOCAL DOCKER FALLBACK ($0)[/bold yellow]"
    live_txt = (
        f"{routing.live_used_minutes:.0f} / {routing.live_included_minutes:.0f} min used (live from GitHub API)"
        if (routing.live_included_minutes is not None and routing.live_used_minutes is not None)
        else "Live billing API unavailable — using workflow-failure & reset-day detection"
    )
    console.print(
        Panel(
            f"Active CI Target: {badge}\n"
            f"Routing Mode: `{cfg.local_runners.routing_mode}` | Allow Paid Overage: `{cfg.local_runners.allow_paid_github_overage}`\n"
            f"Live GitHub Allowance: {live_txt}\n"
            f"Monthly Reset Day: {routing.billing_reset_day or 'auto-detect (or pass --reset-day)'}\n"
            f"Local Docker Runners Needed Now: {'YES' if routing.should_local_runners_be_active else 'NO (PC stays 100% free)'}\n"
            f"Reason: {routing.reason}",
            title="[bold cyan]Vanilla CI Quota & Fallback Router[/bold cyan]",
            expand=False,
        )
    )
    if routing.rerun_commands:
        console.print("[bold]Local fallback rerun command:[/bold]")
        for rc in routing.rerun_commands:
            console.print(f"  {rc}")


@skills_app.command("list")
def cmd_skills_list() -> None:
    """List built-in skills (`software-engineer` is always loaded; others switch dynamically)."""
    table = Table(title="Vanilla Skills (Token-Economical Routing)")
    table.add_column("Skill", style="bold cyan")
    table.add_column("Mode")
    table.add_column("Token Budget")
    table.add_column("Purpose")
    for sk in list_builtin_skills():
        mode = "[green]ALWAYS[/green]" if sk["always_loaded"] else "[dim]dynamic[/dim]"
        table.add_row(sk["name"], mode, sk["token_budget_hint"], sk["summary"])
    console.print(table)


@skills_app.command("route")
def cmd_skills_route(
    task: str = typer.Argument(..., help="Describe the current task to preview active skills."),
) -> None:
    """Show the exact token-economical skills activated for a task (`software-engineer` + top 1-2 matches)."""
    active = route_skills_for_task(task)
    console.print(render_active_skills_block(active))


@skills_app.command("search")
def cmd_skills_search(
    query: str = typer.Argument(..., help="Capability to search on Anthropic & Google skill marketplaces."),
) -> None:
    """Search Anthropic's Claude skill marketplace and Google's Gemini CLI skill/extension catalogs."""
    cfg = load_config()
    res = search_skill_marketplaces(query, cfg=cfg)
    console.print_json(json.dumps(res))


@context_app.command("check")
def cmd_context_check(
    tokens: int | None = typer.Option(None, "--tokens", help="Check a specific token count (omit to scan live session)."),
    model: str | None = typer.Option(None, "--model", help="Model key (e.g. claude, gemini)."),
) -> None:
    """Check whether context sits inside the 20%-40% sweet spot or needs seamless fresh-window rotation."""
    cfg = load_config()
    if tokens is not None:
        st = evaluate_context_load(cfg, tokens, model_key=model)
        console.print_json(json.dumps(st.__dict__))
        return
    folder = cfg.project.path if cfg.project else str(Path.cwd())
    res = check_live_folder_context(cfg, folder, model_key=model)
    console.print_json(json.dumps(res))


@context_app.command("rotate")
def cmd_context_rotate(
    role: str = typer.Argument("studio", help="Session role: studio or coordinator."),
    goal: str = typer.Option(..., "--goal", "-g", help="Current goal."),
    next_step: str = typer.Option(..., "--next", "-n", help="Exact next step for the fresh window."),
    decision: list[str] = typer.Option([], "--decision", "-d", help="Decision already made (repeatable)."),
) -> None:
    """Save a compact <=80-line handoff capsule to seamlessly resume in a fresh low-context window."""
    path = save_handoff_capsule(role=role, goal=goal, decisions=decision, next_step=next_step)
    console.print(f"[green]Handoff capsule saved:[/green] {path}")
    console.print(f"Resume cleanly in a fresh window: [bold]vanilla {'home --resume' if role == 'studio' else 'coordinator start'}[/bold]")


@app.command("version", rich_help_panel="Advanced / Automation")
def cmd_version() -> None:
    """Show Vanilla version."""
    console.print(f"vanilla {__version__}")


@app.command("onboard", rich_help_panel="Everyday Cockpit")
def cmd_onboard(
    reset: bool = typer.Option(False, "--reset", help="Clear saved checkpoint and start from Step 1."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Non-interactive mode: accept smart defaults across all 14 steps."),
    project: Path | None = typer.Option(None, "--project", help="Default project path to inspect."),
    no_ai: bool = typer.Option(False, "--no-ai", help="Disable live Claude/Gemini Q&A inside onboarding."),
    thread_id: str = typer.Option("default", "--thread", help="Checkpoint thread ID."),
) -> None:
    """Run the 2-phase, 14-step LangGraph onboarding sequence (no step can be skipped)."""
    from vanilla.onboarding.graph import (
        NonInteractivePrompter,
        RichTerminalPrompter,
        format_onboarding_steps_table,
        run_onboarding,
    )

    prompter = (
        NonInteractivePrompter()
        if yes
        else RichTerminalPrompter(console=console, allow_llm_qa=not no_ai)
    )
    state = run_onboarding(
        prompter=prompter,
        reset=reset,
        thread_id=thread_id,
        project_path_default=project,
    )
    console.print(format_onboarding_steps_table(state.get("completed_steps")))
    if state.get("aborted"):
        console.print("[yellow]Onboarding paused/aborted before saving. Run `vanilla onboard` to resume.[/yellow]")
        raise typer.Exit(code=1)
    console.print(
        Panel(
            f"Config saved: {state.get('config_saved_path')}\n"
            f"Generated {len(state.get('applied_paths', []))} file(s) under {vanilla_home() / 'generated'}\n\n"
            "Next steps:\n"
            "  • Run `vanilla doctor` to verify CLIs & MCP setup\n"
            "  • Run `vanilla lanes list` to inspect your lanes\n"
            "  • Run `vanilla mcp serve --transport stdio` (or register it in Claude/Gemini)\n"
            "  • Run `vanilla coordinator start` to launch your Coordinator",
            title="[bold green]Vanilla Onboarding Complete[/bold green]",
            expand=False,
        )
    )


@app.command("status", rich_help_panel="Design, Safety & Hardware")
def cmd_status() -> None:
    """Show current Vanilla configuration, hardware profile, lanes, and recent light metrics."""
    cfg = load_config()
    if not cfg.onboarded:
        console.print("[yellow]Vanilla is not onboarded yet. Run `vanilla onboard` first.[/yellow]")
        raise typer.Exit(code=1)

    proj = cfg.project
    hw = cfg.hardware
    summary = summarize_metrics(days=7)

    console.print(
        Panel(
            f"Primary CLI: [bold]{cfg.user.primary_agent.value}[/bold] "
            f"(enabled: {', '.join(a.value for a in cfg.user.enabled_agents)})\n"
            f"Project: [bold]{proj.name if proj else 'none'}[/bold] "
            f"({proj.project_type.value if proj else '-'}) @ {proj.path if proj else '-'}\n"
            f"Hardware: {hw.cpu_model} ({hw.cpu_physical_cores}C/{hw.cpu_logical_cores}T), "
            f"{hw.ram_total_gb:.1f} GB RAM, {len(hw.gpus)} GPU(s)\n"
            f"Weekly routine: {'ON (' + cfg.weekly_routine.day_of_week + f' {cfg.weekly_routine.hour:02d}:{cfg.weekly_routine.minute:02d})' if cfg.weekly_routine.enabled else 'OFF'}\n"
            f"Tools: clock={cfg.tools.clock_enabled}, calc={cfg.tools.calculator_enabled}, librarian={cfg.tools.librarian_mode}\n"
            f"Metrics (7d): {summary['total_runs']} lane run(s), {summary['total_tool_calls']} MCP call(s)",
            title="[bold cyan]Vanilla Status[/bold cyan]",
            expand=False,
        )
    )


@app.command("setup", rich_help_panel="Advanced / Automation")
def cmd_setup(
    apply: bool = typer.Option(False, "--apply", help="Execute pending installations (default is preview/dry-run)."),
    agents: str = typer.Option(
        "claude,gemini", "--agents", help="Comma-separated desired AI CLIs (claude, gemini)."
    ),
    with_gpu_librarian: bool = typer.Option(
        False, "--with-gpu-librarian", help="Include pinned CUDA/MPS PyTorch + BGE embeddings on capable GPUs."
    ),
    register_mcp: bool = typer.Option(
        False, "--register-mcp", help="Merge Vanilla MCP stdio entry into ~/.gemini/settings.json."
    ),
) -> None:
    """Discover hardware & OS, plan reliable software versions fitting this machine, and optionally install."""
    env = discover_environment()
    hw = discover_hardware()
    desired = [AgentName(a.strip()) for a in agents.split(",") if a.strip() in ("claude", "gemini")]
    plan = build_install_plan(
        env,
        hw,
        desired_agents=desired or [AgentName.CLAUDE, AgentName.GEMINI],
        include_gpu_librarian=with_gpu_librarian,
    )

    table = Table(
        title=f"Vanilla Hardware-Matched Setup ({plan.hardware_tier.value} | pkg={plan.package_manager})"
    )
    table.add_column("Component", style="bold")
    table.add_column("Status")
    table.add_column("Reliable Version")
    table.add_column("Command")
    for act in plan.actions:
        table.add_row(
            act.component,
            "[green]installed[/green]" if act.already_installed else "[yellow]to install[/yellow]",
            act.version_spec,
            " ".join(act.command) if (not act.already_installed and act.command) else act.notes or "-",
        )
    console.print(table)

    if not apply:
        if plan.pending_actions:
            console.print("[dim]Preview only. Run `vanilla setup --apply` to install missing components.[/dim]")
        else:
            console.print("[green]All planned components are already installed.[/green]")
    else:
        results = execute_install_plan(plan, dry_run=False)
        failed = [r for r in results if not r.ok and not r.skipped]
        for r in results:
            if not r.skipped:
                tag = "[green]OK[/green]" if r.ok else f"[red]FAIL (rc={r.returncode})[/red]"
                console.print(f"  {tag} {r.component}")
        if failed:
            raise typer.Exit(code=1)

    if register_mcp:
        gemini_settings = Path.home() / ".gemini" / "settings.json"
        stdio_cmd = resolve_mcp_stdio_command(profile="core")
        merge_mcp_into_settings(
            gemini_settings,
            "vanilla",
            {"command": stdio_cmd[0], "args": stdio_cmd[1:]},
        )
        console.print(f"[green]Registered Vanilla MCP in {gemini_settings}[/green]")


_LIBRARIAN_BADGES = {
    "gpu": "[green]GPU[/green]",
    "keyword": "[green]KEYWORD[/green]",
    "fallback": "[yellow]KEYWORD (fallback)[/yellow]",
    "disabled": "[dim]off[/dim]",
}


@app.command("doctor", rich_help_panel="Everyday Cockpit")
def cmd_doctor() -> None:
    """Verify environment, installed AI CLIs (Claude & Gemini), hardware, and Vanilla setup."""
    env = discover_environment()
    hw = discover_hardware()
    agents = detect_installed_agents()
    cfg = load_config()

    table = Table(title="Vanilla Doctor")
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Details")

    table.add_row(
        "Onboarding",
        "[green]OK[/green]" if cfg.onboarded else "[yellow]PENDING[/yellow]",
        f"Config at {vanilla_home() / 'config.yaml'}" if cfg.onboarded else "Run `vanilla onboard`",
    )
    for agent_name, avail in agents.items():
        hint = get_backend(agent_name).install_hint()
        table.add_row(
            f"CLI: {agent_name.value}",
            "[green]OK[/green]" if avail.installed else "[yellow]NOT FOUND[/yellow]",
            f"{avail.path} ({avail.version or 'installed'})" if avail.installed else f"Install: {hint}",
        )
    for tool_name in ("git", "gh", "docker", "uv", "openspec"):
        av = env.tools.get(tool_name)
        table.add_row(
            f"Tool: {tool_name}",
            "[green]OK[/green]" if (av and av.installed) else ("[yellow]MISSING[/yellow]" if tool_name == "openspec" else "[dim]missing[/dim]"),
            (av.version or av.path or "") if (av and av.installed) else ("Run `vanilla setup --apply` (enforced)" if tool_name == "openspec" else "Optional"),
        )
    table.add_row(
        "Hardware",
        "[green]OK[/green]",
        f"{hw.cpu_logical_cores} threads, {hw.ram_available_gb:.1f}/{hw.ram_total_gb:.1f} GB RAM free, "
        f"{hw.disk_free_gb:.1f} GB disk free, {len(hw.gpus)} GPU(s)",
    )
    lib_state, lib_detail = describe_librarian(cfg)
    table.add_row("Librarian", _LIBRARIAN_BADGES[lib_state], lib_detail)
    console.print(table)


@app.command("switch", rich_help_panel="Everyday Cockpit")
def cmd_switch(
    agent: AgentName = typer.Argument(..., help="Target AI CLI: claude or gemini."),
    lane: str | None = typer.Option(None, "--lane", help="Switch only a single named lane."),
    all_lanes: bool = typer.Option(
        False, "--all-lanes", help="Also switch every configured lane to this CLI."
    ),
    auto_failover: bool | None = typer.Option(
        None,
        "--auto-failover/--no-auto-failover",
        help="Toggle automatic failover to the alternate CLI on allowance/rate limits.",
    ),
) -> None:
    """Switch active AI CLI between Claude Code and Gemini CLI (globally or per lane)."""
    cfg = load_config()
    try:
        updated = cfg.switch_agent(agent, lane_name=lane, update_all_lanes=all_lanes)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if auto_failover is not None:
        cfg.user.auto_failover = auto_failover
    save_config(cfg)
    apply_generated_files(cfg)
    console.print(
        f"[green]Switched {', '.join(updated)} -> {agent.value}[/green] "
        f"(auto-failover: {'ON' if cfg.user.auto_failover else 'OFF'})."
    )


@app.command("research", rich_help_panel="Advanced / Automation")
def cmd_research(
    topic: str = typer.Argument(..., help="Topic or question to research."),
    domain: ResearchDomain = typer.Option(
        ResearchDomain.AUTO,
        "--domain",
        "-d",
        help="Domain focus: auto|software|medical|science|engineering|legal|finance|general",
    ),
    goal: str = typer.Option("", "--goal", "-g", help="Optional goal context to align results with."),
    max_rounds: int | None = typer.Option(None, "--max-rounds", help="Bounded search rounds (1-5)."),
    plan_only: bool = typer.Option(
        False, "--plan-only", help="Print the search strategy without executing network queries."
    ),
    llm: bool = typer.Option(
        False, "--llm", help="Use Claude/Gemini to synthesize a 4-bullet summary of retrieved sources."
    ),
) -> None:
    """Employ the Researcher: strategy first, Google + domain portals, bounded eyeball loop, concise brief."""
    cfg = load_config()
    if plan_only:
        strat = build_research_strategy(
            topic,
            domain=domain,
            goal_context=goal,
            max_rounds=max_rounds or cfg.researcher.max_rounds,
            max_results=cfg.researcher.max_results,
            profession_hint=cfg.researcher.profession,
            custom_portals=cfg.researcher.custom_portals,
        )
        console.print_json(
            json.dumps(
                {
                    "topic": strat.topic,
                    "domain": strat.domain.value,
                    "rationale": strat.rationale,
                    "portals": strat.portals,
                    "queries": strat.queries,
                    "max_rounds": strat.max_rounds,
                }
            )
        )
        return

    res = run_research(
        topic,
        cfg=cfg,
        domain=domain,
        goal_context=goal,
        max_rounds=max_rounds,
        use_llm_synthesis=llm,
    )
    console.print(res["brief_markdown"])
    console.print(f"[dim]Saved brief: {res['saved_path']}[/dim]")


@app.command("level", rich_help_panel="Design, Safety & Hardware")
def cmd_level(
    level: ExperienceLevel | None = typer.Argument(
        None, help="Set conversational & onboarding level: noob | normal | pro (omit to view current)."
    ),
) -> None:
    """View or switch your experience level (noob | normal | pro) anytime — never locked in."""
    cfg = load_config()
    if level is None:
        console.print(f"Current experience level: [bold cyan]{cfg.user.experience_level.value}[/bold cyan]")
        return
    cfg.user.experience_level = level
    cfg.user.plain_language = level != ExperienceLevel.PRO
    save_config(cfg)
    apply_generated_files(cfg)
    console.print(
        f"[green]Experience level switched to '{level.value}'[/green] — updated CLAUDE.md, GEMINI.md, and ANTIGRAVITY.md."
    )


@app.command("auth", rich_help_panel="Design, Safety & Hardware")
def cmd_auth(
    provider: AgentName | None = typer.Argument(
        None, help="Optional provider to connect/update: claude or gemini (omit to check status)."
    ),
    api_key: str | None = typer.Option(
        None, "--api-key", help="Save an API key privately into ~/.vanilla/.env (never in Git)."
    ),
) -> None:
    """Check Anthropic (Claude) & Google (Gemini) credentials, or connect a second provider anytime."""
    cfg = load_config()
    if provider and api_key:
        env_path = save_api_key(provider, api_key)
        if provider not in cfg.user.enabled_agents:
            cfg.user.enabled_agents.append(provider)
            save_config(cfg)
        console.print(f"[green]Saved {provider.value} API key privately in {env_path}.[/green]")
        return

    targets = [provider] if provider else [AgentName.CLAUDE, AgentName.GEMINI]
    table = Table(title="AI Provider Credentials")
    table.add_column("Provider", style="bold cyan")
    table.add_column("Status")
    table.add_column("Details")
    for p in targets:
        st = detect_provider_credentials(p)
        badge = "[green]CONNECTED[/green]" if st.connected else "[yellow]NOT CONNECTED[/yellow]"
        table.add_row(p.value, badge, st.detail)
    console.print(table)

    for p in targets:
        st = detect_provider_credentials(p)
        if not st.connected:
            console.print(
                Panel(
                    credential_guide(p, cfg.user.experience_level),
                    title=f"[yellow]How to connect {p.value.title()}[/yellow]",
                    expand=False,
                )
            )


def _print_delivery_checklist(items: list[ReadinessItem]) -> None:
    badges = {
        "ok": "[green]OK[/green]",
        "todo": "[yellow]TO DO[/yellow]",
        "unknown": "[yellow]UNKNOWN[/yellow]",
        "n/a": "[dim]n/a[/dim]",
    }
    table = Table(title="Delivery Ground Rules")
    table.add_column("Rule", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    table.add_column("How to fix")
    for item in items:
        table.add_row(item.name, badges.get(item.status, item.status), item.detail, item.fix)
    console.print(table)


@delivery_app.command("status")
def cmd_delivery_status() -> None:
    """Show whether the ground rules for agent push authority are in place. Changes nothing."""
    items = phase0_readiness(load_config())
    _print_delivery_checklist(items)
    if readiness_ok(items):
        console.print("[green]All ground rules are in place.[/green]")
    else:
        console.print("Run `vanilla delivery setup --apply` to put the missing rules in place.")


@delivery_app.command("setup")
def cmd_delivery_setup(
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Install lane push guards and add the GitHub rule that blocks force pushes to and deletion of the main branch.",
    ),
) -> None:
    """Put the delivery ground rules in place (dry run unless `--apply`)."""
    cfg = load_config()
    if not apply:
        _print_delivery_checklist(phase0_readiness(cfg))
        console.print(
            "Dry run — nothing was changed. `--apply` installs the lane push guards on this computer and adds "
            "one rule on GitHub: the main branch can no longer be force-pushed or deleted, by anyone."
        )
        return

    for lane_name, outcome in install_lane_push_guards(cfg).items():
        console.print(f"Lane '{lane_name}' push guard: {outcome}")
    result = apply_main_protection(cfg)
    colour = "green" if result["ok"] else "yellow"
    console.print(f"[{colour}]Main branch protection:[/{colour}] {result['detail']}")

    items = phase0_readiness(cfg)
    _print_delivery_checklist(items)
    if not readiness_ok(items):
        raise typer.Exit(code=1)


@delivery_app.command("token")
def cmd_delivery_token() -> None:
    """Store the limited GitHub key that agents use instead of your own login (typed hidden, saved in ~/.vanilla/.env)."""
    console.print(
        "Create a fine-grained GitHub token for this one repository that can read and write code, pull "
        "requests and issues, and read Actions — and nothing else (no secrets, no settings, no admin)."
    )
    token = typer.prompt("Paste the token", hide_input=True)
    try:
        env_path = save_agent_github_token(token)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Saved privately in {env_path}.[/green] Lane agents will use it from their next run.")


@app.command("explain", rich_help_panel="Everyday Cockpit")
def cmd_explain(
    term: str | None = typer.Argument(
        None, help="Any tech term in plain English (e.g. terminal, github, 'pull request', sentry, dns)."
    ),
) -> None:
    """Explain any developer, GitHub, or AI term in plain, jargon-free English."""
    if not term:
        table = Table(title="Vanilla Plain-English Glossary (`vanilla explain <term>`)")
        table.add_column("Term", style="bold cyan")
        table.add_column("What it means")
        for key, desc in sorted(CONCEPT_GLOSSARY.items()):
            table.add_row(key, desc)
        console.print(table)
        return
    hit = lookup_concept(term)
    if hit:
        console.print(Panel(hit, title=f"[bold cyan]Plain English: {term}[/bold cyan]", expand=False))
    else:
        console.print(
            f"[yellow]I don't have a built-in glossary card for '{term}' yet.[/yellow] "
            f"Run `vanilla explain` to list all {len(CONCEPT_GLOSSARY)} built-in terms, "
            "or ask `vanilla research \"what is " + term + " explained simply\"`."
        )


@app.command("maintain", rich_help_panel="Advanced / Automation")
def cmd_maintain(
    apply: bool = typer.Option(
        False, "--apply", help="Safely refresh Librarian project & reference shelf indexes now."
    ),
) -> None:
    """One-command hardware, disk, RAM, Docker, CLI, and Librarian shelf upkeep check."""
    cfg = load_config()
    findings = run_maintenance_check(cfg, apply=apply)
    table = Table(title="Vanilla Hardware & Software Maintenance")
    table.add_column("Area", style="bold")
    table.add_column("Status")
    table.add_column("Summary")
    table.add_column("Next Step")
    for f in findings:
        badge = (
            "[green]OK[/green]"
            if f.status == "ok"
            else ("[yellow]WARN[/yellow]" if f.status == "warn" else "[cyan]ACTION[/cyan]")
        )
        table.add_row(f.area, badge, f.plain_summary, f.suggested_command or "-")
    console.print(table)


@ops_app.command("status")
def cmd_ops_status() -> None:
    """Plain-language Production Readiness Checklist (CI, Dependabot, Sentry, Resend, Domain/HTTPS)."""
    cfg = load_config()
    items = inspect_production_ops(cfg)
    table = Table(title="Production Ops Readiness (Mature Project Autopilot)")
    table.add_column("Service", style="bold cyan")
    table.add_column("Status")
    table.add_column("What it does")
    table.add_column("Agent handles")
    table.add_column("Your step")
    for it in items:
        badge = (
            "[green]READY[/green]"
            if it.status == "ready"
            else ("[yellow]PARTIAL[/yellow]" if it.status == "partial" else "[dim]NOT SET UP[/dim]")
        )
        table.add_row(it.service, badge, it.plain_purpose, it.agent_handles, it.owner_step)
    console.print(table)


@ops_app.command("setup")
def cmd_ops_setup(
    service: str = typer.Argument(..., help="Service to set up: ci | dependabot | sentry | resend | domain"),
    apply: bool = typer.Option(
        False, "--apply", help="Write generated CI/Dependabot files directly into your project repo."
    ),
) -> None:
    """Generate working CI/Dependabot config or a plain-English agent + owner setup guide (Sentry, Resend, Domain)."""
    cfg = load_config()
    try:
        res = setup_ops_service(cfg, service, apply_files=apply)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]{res['summary']}[/green]")
    for p in res.get("written", []):
        console.print(f"  Written: {p}")
    if res.get("next_step"):
        console.print(f"  Next: {res['next_step']}")
    if res.get("guide"):
        console.print(Panel(res["guide"], title=f"[bold cyan]{service.title()} Setup[/bold cyan]", expand=False))


@app.command("sync-files", rich_help_panel="Advanced / Automation")
def cmd_sync_files() -> None:
    """Regenerate CLAUDE.md, GEMINI.md, MCP config snippets, clock hooks, and queue templates."""
    cfg = load_config()
    paths = apply_generated_files(cfg)
    console.print(f"[green]Generated {len(paths)} files under {vanilla_home()}:[/green]")
    for p in paths:
        console.print(f"  - {p}")


# ------------------------------------------------------------------ lanes


@lanes_app.command("list")
def cmd_lanes_list() -> None:
    """List all configured lanes and their live status."""
    cfg = load_config()
    if not cfg.lanes:
        console.print("[yellow]No lanes configured. Add one with `vanilla lanes add <name>`.[/yellow]")
        return
    table = Table(title="Build Lanes")
    table.add_column("Name", style="bold cyan")
    table.add_column("Weight")
    table.add_column("Agent")
    table.add_column("Open / Done")
    table.add_column("Branch / State")
    table.add_column("Folder")

    for ln in cfg.lanes:
        st = lane_status(cfg, ln)
        state_bits = [st["branch"] if st["folder_exists"] else "[red]missing[/red]"]
        if st["dirty_files"]:
            state_bits.append(f"[yellow]{st['dirty_files']} dirty[/yellow]")
        if st["stop_chain"]:
            state_bits.append("[red]STOP-CHAIN[/red]")
        if st["gave_up_item"]:
            state_bits.append(f"[red]gave-up:{st['gave_up_item']}[/red]")
        table.add_row(
            ln.name,
            ln.weight,
            st["agent"],
            f"{st['open_count']} / {st['done_count']}",
            " | ".join(state_bits),
            ln.folder,
        )
    console.print(table)


@lanes_app.command("add")
def cmd_lanes_add(
    name: str = typer.Argument(..., help="Unique lane name (e.g. primary, docs, mobile)."),
    folder: Path | None = typer.Option(None, "--folder", help="Working folder for this lane."),
    queue: str | None = typer.Option(None, "--queue", help="Relative path to queue markdown file."),
    weight: Literal["primary", "secondary", "accessory", "custom"] = typer.Option("custom", "--weight"),
    agent: AgentName | None = typer.Option(None, "--agent", help="claude or gemini (default: primary)."),
    model: str = typer.Option("", "--model", help="Default model name."),
    effort: str = typer.Option("", "--effort", help="Default effort level."),
    create_queue: bool = typer.Option(False, "--create-queue", help="Create the queue markdown template if missing."),
) -> None:
    """Add a new build lane to Vanilla."""
    cfg = load_config()
    base_dir = Path(cfg.project.path) if cfg.project else Path.cwd()
    lane_folder = str((folder or (base_dir.parent / f"{base_dir.name}-{name}")).expanduser().resolve())
    queue_file = queue or f"docs/build-queue-{name}.md"
    lane = LaneConfig(
        name=name,
        folder=lane_folder,
        queue_file=queue_file,
        weight=weight,
        agent=agent,
        default_model=model,
        default_effort=effort,
        test_workers=cfg.hardware.recommended_test_workers,
    )
    try:
        cfg.add_lane(lane)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    save_config(cfg)
    apply_generated_files(cfg)

    if create_queue:
        target = Path(lane_folder) / queue_file
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            branch = cfg.project.default_branch if cfg.project else "main"
            target.write_text(render_queue_template(lane, branch), encoding="utf-8")
            console.print(f"Created queue template: {target}")

    console.print(f"[green]Added lane '{name}'[/green] -> {lane_folder} ({queue_file})")


@lanes_app.command("remove")
def cmd_lanes_remove(
    name: str = typer.Argument(..., help="Name of the lane to remove."),
) -> None:
    """Remove a lane from Vanilla configuration (never deletes files on disk)."""
    cfg = load_config()
    try:
        removed = cfg.remove_lane(name)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    save_config(cfg)
    apply_generated_files(cfg)
    console.print(f"[green]Removed lane '{removed.name}' from config[/green] (folder left untouched: {removed.folder}).")


@lanes_app.command("run")
def cmd_lanes_run(
    name: str = typer.Argument(..., help="Lane name to run."),
    once: bool = typer.Option(False, "--once", help="Run at most one item then stop."),
    max_items: int = typer.Option(30, "--max", help="Maximum items to run."),
    agent: AgentName | None = typer.Option(None, "--agent", help="Override CLI agent (claude or gemini)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the exact command without executing."),
) -> None:
    """Run the unattended build-chain loop for a lane."""
    cfg = load_config()
    code = run_lane(
        cfg,
        name,
        once=once,
        max_items=max_items,
        agent_override=agent,
        dry_run=dry_run,
        log_fn=console.print,
    )
    raise typer.Exit(code=code)


@lanes_app.command("watch")
def cmd_lanes_watch(
    once: bool = typer.Option(False, "--once", help="Check once and exit."),
    every: int = typer.Option(60, "--every", help="Polling interval in seconds."),
    min_free_ram_gb: float | None = typer.Option(None, "--min-free-ram-gb", help="RAM alert threshold."),
) -> None:
    """Watch lanes for STOP-CHAIN, gave-up markers, decision issues, and low RAM."""
    cfg = load_config()
    while True:
        alerts = check_lane_alerts(cfg, min_free_ram_gb=min_free_ram_gb)
        if alerts:
            console.print(f"[bold yellow]Lane alerts ({len(alerts)}):[/bold yellow]")
            for a in alerts:
                console.print(f"  - {a}")
            raise typer.Exit(code=0)
        if once:
            console.print("[green]All lanes quiet; nothing to report.[/green]")
            raise typer.Exit(code=3)
        time.sleep(every)


# ------------------------------------------------------------------ coordinator


@coord_app.command("start")
def cmd_coord_start(
    agent: AgentName | None = typer.Option(None, "--agent", help="claude or gemini."),
    remote_control: bool = typer.Option(False, "--remote-control", help="Enable Claude Remote Control."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the command without launching."),
) -> None:
    """Launch an interactive Coordinator session (Claude or Gemini)."""
    cfg = load_config()
    code, cmd = start_coordinator(
        cfg, agent_override=agent, remote_control=remote_control, dry_run=dry_run
    )
    if dry_run:
        console.print(" ".join(cmd))
    raise typer.Exit(code=code)


@coord_app.command("inbox")
def cmd_coord_inbox(
    status: str | None = typer.Option(None, "--status", help="Filter: pending | queued | done | dismissed"),
) -> None:
    """List structured OpenSpec handoffs waiting from Vanilla Studio for the active project."""
    cfg = load_config()
    tickets = list_coordinator_inbox(status=status, cfg=cfg)
    if not tickets:
        console.print("[dim]Coordinator inbox is empty.[/dim]")
        return
    table = Table(title=f"Coordinator OpenSpec Inbox ({cfg.active_project or 'default'})")
    table.add_column("Ticket ID", style="bold cyan")
    table.add_column("Status")
    table.add_column("Title")
    table.add_column("Tasks", justify="right")
    for t in tickets:
        table.add_row(t["id"], t["status"], t["title"], str(len(t.get("tasks") or [])))
    console.print(table)


@coord_app.command("mark")
def cmd_coord_mark(
    ticket_id: str = typer.Argument(..., help="Inbox ticket ID."),
    status: str = typer.Argument(..., help="New status: pending | queued | done | dismissed"),
) -> None:
    """Update the status of an OpenSpec handoff ticket in Coordinator's inbox."""
    cfg = load_config()
    try:
        updated = update_inbox_ticket(ticket_id, status, cfg=cfg)
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Ticket {updated['id']} -> {updated['status']}[/green]")


@coord_app.command("save-state")
def cmd_coord_save_state(
    state_file: Path = typer.Argument(..., help="Path to coordinator-state.md"),
    commit: bool = typer.Option(False, "--commit", help="Commit the stamped state file in git."),
) -> None:
    """Validate <=100-line cap and stamp the exact host clock time on coordinator-state.md."""
    try:
        res = save_coordinator_state(state_file, commit=commit)
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]State saved[/green] ({res['lines']} lines) — {res['stamped']}")


# ------------------------------------------------------------------ weekly routines


@routine_app.command("head-librarian")
def cmd_routine_hl(
    skip_agent: bool = typer.Option(False, "--skip-agent", help="Facts & health X-ray only (dry run)."),
    agent: AgentName | None = typer.Option(None, "--agent", help="Override agent (claude or gemini)."),
) -> None:
    """Run the weekly Head Librarian housekeeping routine."""
    cfg = load_config()
    out = run_head_librarian(cfg, skip_agent=skip_agent, agent_override=agent)
    console.print(f"[green]Head Librarian brief written:[/green] {out}")


@routine_app.command("research")
def cmd_routine_research(
    skip_network: bool = typer.Option(
        False, "--skip-network", help="Skip external web searches (still prints local audits & 20-40% model budgets)."
    ),
) -> None:
    """Run Step 2 of the weekly routine: CVE scan, tech-stack updates, and AI model context-window check."""
    cfg = load_config()
    out = run_weekly_research(cfg, skip_network=skip_network)
    console.print(f"[green]Weekly research brief written:[/green] {out}")


@routine_app.command("accountant")
def cmd_routine_accountant(
    skip_gh: bool = typer.Option(False, "--skip-gh", help="Skip live `gh` Actions query."),
    month: str | None = typer.Option(None, "--month", help="Target month YYYY-MM (default: current)."),
) -> None:
    """Run Step 3 of the weekly routine: Accountant report (budgets, spend, Actions minutes, allowances)."""
    cfg = load_config()
    out = run_weekly_accountant(cfg, skip_gh=skip_gh, month=month)
    console.print(f"[green]Weekly accounting brief written:[/green] {out}")


@routine_app.command("ceo")
def cmd_routine_ceo(
    skip_agent: bool = typer.Option(False, "--skip-agent", help="Deterministic strategy & Coordinator handover only."),
    agent: AgentName | None = typer.Option(None, "--agent", help="Override agent (claude or gemini)."),
) -> None:
    """Run Step 4 of the weekly routine: CEO strategy review (hard-capped at <=2 retours) & Coordinator handover."""
    cfg = load_config()
    res = run_weekly_ceo(cfg, skip_agent=skip_agent, agent_override=agent)
    console.print(f"[green]CEO Strategy:[/green] {res['strategy_path']}")
    console.print(f"[green]Coordinator Handover:[/green] {res['handover_path']} (retours: {res['retours_used']}/{res['retour_cap']})")


@routine_app.command("site-check")
def cmd_routine_sc(
    skip_agent: bool = typer.Option(False, "--skip-agent", help="Deterministic site facts only."),
    agent: AgentName | None = typer.Option(None, "--agent", help="Override agent (claude or gemini)."),
) -> None:
    """Run Step 5 of the weekly routine: strictly read-only Coordinator Site Check."""
    cfg = load_config()
    out = run_site_check(cfg, skip_agent=skip_agent, agent_override=agent)
    console.print(f"[green]Executive brief written:[/green] {out}")


@routine_app.command("system-check")
def cmd_routine_system_check() -> None:
    """Report what changed on this computer since the last check (hardware, software, mismatched settings). No AI; changes nothing."""
    out = run_weekly_system_check(load_config())
    console.print(f"[green]System check written:[/green] {out}")
    text = out.read_text(encoding="utf-8")
    summary = text.split("## This computer now", 1)[0].split("## What changed since the last check", 1)[-1]
    console.print("[bold]What changed since the last check[/bold]" + summary.rstrip())


@routine_app.command("weekly")
def cmd_routine_weekly(
    skip_agent: bool = typer.Option(False, "--skip-agent"),
    skip_network: bool = typer.Option(False, "--skip-network"),
    agent: AgentName | None = typer.Option(None, "--agent"),
) -> None:
    """Run the full 5-step weekly chain: Librarian -> Researcher -> Accountant -> CEO -> Coordinator."""
    cfg = load_config()
    if cfg.weekly_routine.system_check_enabled:
        sysc = run_weekly_system_check(cfg)
        console.print(f"[green]Pre-flight (System Check, no AI):[/green] {sysc}")
    if cfg.weekly_routine.head_librarian_enabled:
        hl = run_head_librarian(cfg, skip_agent=skip_agent, agent_override=agent)
        console.print(f"[green]Step 1 (Head Librarian):[/green] {hl}")
    if cfg.weekly_routine.research_enabled:
        wr = run_weekly_research(cfg, skip_network=skip_network)
        console.print(f"[green]Step 2 (Weekly Researcher):[/green] {wr}")
    if cfg.weekly_routine.accountant_enabled:
        ac = run_weekly_accountant(cfg, skip_gh=skip_network)
        console.print(f"[green]Step 3 (Weekly Accountant):[/green] {ac}")
    if cfg.weekly_routine.ceo_enabled:
        ceo = run_weekly_ceo(cfg, skip_agent=skip_agent, agent_override=agent)
        console.print(
            f"[green]Step 4 (CEO Strategy -> Handover):[/green] {ceo['strategy_path']} "
            f"(retours: {ceo['retours_used']}/{ceo['retour_cap']})"
        )
    if cfg.weekly_routine.site_check_enabled:
        sc = run_site_check(cfg, skip_agent=skip_agent, agent_override=agent)
        console.print(f"[green]Step 5 (Coordinator Site Check):[/green] {sc}")


@routine_app.command("schedule")
def cmd_routine_schedule() -> None:
    """Print cron, systemd timer, and Windows Task Scheduler commands for the agreed weekly routine."""
    cfg = load_config()
    info = render_schedule_instructions(cfg)
    console.print(
        Panel(
            f"Schedule: {info['day']} at {info['time']} (enabled={info['enabled']})\n\n"
            f"[bold]Cron (Linux/macOS/WSL):[/bold]\n{info['cron']}\n\n"
            f"[bold]systemd user timer:[/bold]\n{info['systemd_timer']}\n"
            f"[bold]Windows PowerShell:[/bold]\n{info['windows_powershell']}",
            title="[bold cyan]Weekly Routine Schedule[/bold cyan]",
            expand=False,
        )
    )


# ------------------------------------------------------------------ accountant


@account_app.command("report")
def cmd_account_report(
    month: str | None = typer.Option(None, "--month", help="Target month YYYY-MM (default: current)."),
    skip_gh: bool = typer.Option(False, "--skip-gh", help="Skip live `gh` Actions lookup."),
    as_json: bool = typer.Option(False, "--json", help="Print raw JSON summary."),
) -> None:
    """Show monthly accounting report: budget, spend, projection, Actions minutes, tokens & allowances."""
    cfg = load_config()
    summary = build_accounting_summary(cfg, month=month, skip_gh=skip_gh)
    if as_json:
        console.print_json(json.dumps(summary))
    else:
        console.print(render_accounting_markdown(summary))


@account_app.command("log-expense")
def cmd_account_log_expense(
    amount: float = typer.Argument(..., help="Expense amount."),
    description: str = typer.Argument(..., help="What the expense is for."),
    provider: str = typer.Option("other", "--provider", "-p"),
    category: str = typer.Option("other", "--category", "-c", help="subscription|api|ci|cloud|other"),
) -> None:
    """Record a variable or one-off expense in the Accountant ledger."""
    cfg = load_config()
    rec = log_expense(
        amount=amount,
        description=description,
        provider=provider,
        category=category,
        currency=cfg.accountant.currency,
    )
    console.print(
        f"[green]Logged expense #{rec['id']}:[/green] {rec['currency']} {rec['amount']:,.2f} ({rec['description']})"
    )


@account_app.command("log-allowance")
def cmd_account_log_allowance(
    provider: str = typer.Argument(..., help="Subscription provider (e.g. claude, gemini)."),
    used_pct: float = typer.Argument(..., help="Percentage of weekly allowance used (0-100)."),
    note: str = typer.Option("", "--note", "-n"),
) -> None:
    """Record your latest weekly subscription allowance percentage."""
    try:
        rec = log_allowance(provider=provider, used_pct=used_pct, note=note)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Recorded allowance:[/green] {rec['provider']} at {rec['used_pct']}%")


@account_app.command("add-subscription")
def cmd_account_add_sub(
    name: str = typer.Argument(..., help="Subscription name (e.g. 'Claude Max', 'Gemini Pro')."),
    monthly_cost: float = typer.Argument(..., help="Fixed monthly cost."),
    provider: str = typer.Option("other", "--provider", "-p"),
    note: str = typer.Option("", "--note", "-n"),
) -> None:
    """Add a recurring monthly subscription to Vanilla's Accountant config."""
    cfg = load_config()
    cfg.accountant.subscriptions.append(
        SubscriptionEntry(
            name=name,
            provider=provider,
            monthly_cost=monthly_cost,
            weekly_allowance_note=note,
        )
    )
    save_config(cfg)
    apply_generated_files(cfg)
    console.print(
        f"[green]Added subscription '{name}'[/green] ({cfg.accountant.currency} {monthly_cost:,.2f}/mo). "
        f"Total fixed: {cfg.accountant.currency} {cfg.accountant.fixed_monthly_total():,.2f}/mo."
    )


@account_app.command("set-budget")
def cmd_account_set_budget(
    monthly_budget: float = typer.Argument(..., help="Monthly budget limit."),
    currency: str | None = typer.Option(None, "--currency", help="USD, EUR, GBP, etc."),
) -> None:
    """Update the monthly budget target."""
    cfg = load_config()
    cfg.accountant.monthly_budget = monthly_budget
    if currency:
        cfg.accountant.currency = currency.upper()
    save_config(cfg)
    apply_generated_files(cfg)
    console.print(
        f"[green]Monthly budget updated:[/green] {cfg.accountant.currency} {cfg.accountant.monthly_budget:,.2f}"
    )


# ------------------------------------------------------------------ MCP & direct tools


@mcp_app.command("serve")
def cmd_mcp_serve(
    transport: Literal["stdio", "streamable-http"] = typer.Option("stdio", "--transport"),
    profile: Literal["core", "studio", "ops", "full"] = typer.Option(
        "core",
        "--profile",
        help="Tool profile: core (12 tools, ~70% less context tax), studio (19), ops (23), or full (42).",
    ),
) -> None:
    """Start the Vanilla MCP server (defaults to lean 12-tool `core` profile to protect weekly tokens)."""
    from vanilla.mcp_server import serve_mcp

    serve_mcp(transport=transport, profile=profile)


@tools_app.command("clock")
def cmd_tools_clock(
    tz: str | None = typer.Option(None, "--tz", help="Optional IANA timezone (e.g. UTC, Europe/Paris)."),
    since: str | None = typer.Option(None, "--since", help="Compute exact elapsed duration from ISO timestamp."),
) -> None:
    """Print exact host clock time or elapsed duration."""
    res = clock_diff(since) if since else clock_now(tz)
    console.print_json(json.dumps(res))


@tools_app.command("calc")
def cmd_tools_calc(
    expression: str = typer.Argument(..., help="Math expression, e.g. 'pct(190000, 1000000)'"),
) -> None:
    """Evaluate a deterministic math expression safely."""
    try:
        res = calculate(expression)
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"{res['expression']} = [bold green]{res['formatted']}[/bold green]")


@tools_app.command("librarian")
def cmd_tools_librarian(
    mode: str | None = typer.Argument(
        None,
        help="`install` (download and start the GPU Librarian on this computer), or switch mode: `external` "
        "(GPU Librarian, keyword fallback), `builtin` (keyword only), `disabled`. Omit to see which is answering.",
    ),
) -> None:
    """Show which Librarian is answering, install the GPU Librarian here, or switch between it and keyword search."""
    cfg = load_config()
    if mode == "install":
        if not _install_managed_librarian(cfg):
            raise typer.Exit(code=1)
        return
    if mode is not None:
        if mode not in ("builtin", "external", "disabled"):
            console.print("[red]Choose one of: install, external, builtin, disabled.[/red]")
            raise typer.Exit(code=1)
        cfg.tools.librarian_mode = mode  # type: ignore[assignment]
        save_config(cfg)
        reset_librarian_caches()
        console.print(f"[green]Librarian mode set to `{mode}`.[/green]")
    state, detail = describe_librarian(cfg)
    console.print(f"{_LIBRARIAN_BADGES[state]}  {detail}")


@tools_app.command("refresh")
def cmd_tools_refresh(
    shelf: str | None = typer.Option(None, "--shelf", help="Refresh a named Librarian shelf (e.g. web-guidance) instead of the project."),
    project: str | None = typer.Option(None, "--project", "-p", help="Refresh a specific registered project instead of the active one."),
) -> None:
    """Incrementally refresh the built-in Librarian index (project or reference shelf)."""
    cfg = load_config()
    if shelf:
        shelf_path = cfg.tools.resolve_shelf_path(shelf)
        if not shelf_path:
            console.print(f"[red]Shelf '{shelf}' not found on disk.[/red]")
            raise typer.Exit(code=1)
        lib = BuiltinLibrarian(shelf_path, vanilla_home() / "librarian" / f"shelf-{shelf}.sqlite", is_shelf=True)
        console.print_json(json.dumps(lib.refresh()))
        return
    target = cfg.get_project(project)
    db = cfg.librarian_db_path(project)
    if not target or not db:
        console.print("[red]No project configured. Run `vanilla onboard` or `vanilla projects add` first.[/red]")
        raise typer.Exit(code=1)
    lib = BuiltinLibrarian(
        Path(target.path),
        db,
        preset=preset_for(target.project_type),
    )
    stats = lib.refresh()
    console.print_json(json.dumps(stats))


@tools_app.command("search")
def cmd_tools_search(
    query: str = typer.Argument(..., help="Search query."),
    docs: bool = typer.Option(False, "--docs", help="Search docs/specs instead of code."),
    shelf: str | None = typer.Option(None, "--shelf", help="Query an isolated Librarian reference shelf (e.g. web-guidance)."),
    project: str | None = typer.Option(None, "--project", "-p", help="Query a specific registered project's isolated library."),
) -> None:
    """Search the indexed repository or an isolated Librarian reference shelf."""
    cfg = load_config()
    if shelf:
        shelf_path = cfg.tools.resolve_shelf_path(shelf)
        if not shelf_path:
            console.print(f"[red]Shelf '{shelf}' not found on disk.[/red]")
            raise typer.Exit(code=1)
        lib = BuiltinLibrarian(shelf_path, vanilla_home() / "librarian" / f"shelf-{shelf}.sqlite", is_shelf=True)
        hits = lib.search_files(query, kinds=("doc", "spec"), exclude_tests=False)
        console.print_json(json.dumps(hits))
        return
    target = cfg.get_project(project)
    db = cfg.librarian_db_path(project)
    if not target or not db:
        console.print("[red]No project configured.[/red]")
        raise typer.Exit(code=1)
    lib = BuiltinLibrarian(
        Path(target.path),
        db,
        preset=preset_for(target.project_type),
    )
    hits = (
        lib.search_files(query, kinds=("doc", "spec"), exclude_tests=False)
        if docs
        else lib.search_files(query, kinds=("app", "test"), exclude_tests=True)
    )
    console.print_json(json.dumps(hits))


@tools_app.command("shelves")
def cmd_tools_shelves() -> None:
    """List isolated reference shelves stored by the Librarian (e.g. 212-page web-guidance)."""
    cfg = load_config()
    table = Table(title="Librarian Reference Shelves")
    table.add_column("Shelf", style="bold cyan")
    table.add_column("Status")
    table.add_column("Path / Details")
    for name, scfg in cfg.tools.shelves.items():
        path = cfg.tools.resolve_shelf_path(name)
        if path:
            lib = BuiltinLibrarian(path, vanilla_home() / "librarian" / f"shelf-{name}.sqlite", is_shelf=True)
            st = lib.status()
            state = f"[green]indexed ({st.get('files', 0)} files)[/green]" if st.get("indexed") else "[yellow]on disk (run refresh)[/yellow]"
            table.add_row(name, state, str(path))
        else:
            table.add_row(name, "[dim]not found on disk[/dim]", scfg.description)
    console.print(table)


# ------------------------------------------------------------------ metrics, observe, improve


@app.command("metrics", rich_help_panel="Advanced / Automation")
def cmd_metrics(
    days: int = typer.Option(7, "--days", help="Lookback window in days."),
    claude_sessions: bool = typer.Option(False, "--claude-sessions", help="Also scan local Claude Code session logs."),
) -> None:
    """Display light workflow metrics (runs, retries, context fill, MCP tool usage)."""
    cfg = load_config()
    summary = summarize_metrics(days=days, db_path=metrics_db_path())
    console.print_json(json.dumps(summary))
    if claude_sessions and cfg.project:
        sessions = scan_claude_project_sessions(
            cfg.project.path, sessions_base=cfg.metrics.claude_sessions_dir, days=days
        )
        console.print(f"\nRecent Claude Code sessions ({len(sessions)}):")
        console.print_json(json.dumps(sessions[:10]))


@app.command("observe", rich_help_panel="Advanced / Automation")
def cmd_observe(
    days: int = typer.Option(14, "--days", help="Lookback window in days."),
    no_save: bool = typer.Option(False, "--no-save", help="Preview observations without writing to the ledger."),
) -> None:
    """Analyze workflow metrics over time and propose concrete improvements."""
    cfg = load_config()
    report = observe_workflow(cfg, days=days, persist=not no_save)
    obs = report["observations"]
    if not obs:
        console.print(f"[green]No bottlenecks detected across the last {days} days.[/green]")
        return
    table = Table(title=f"Workflow Observations (last {days} days)")
    table.add_column("ID", justify="right")
    table.add_column("Category")
    table.add_column("Proposal", style="bold")
    table.add_column("Recommendation")
    for item in obs:
        table.add_row(
            str(item.get("id", "-")),
            item["category"],
            item["title"],
            item["recommendation"],
        )
    console.print(table)


@improve_app.command("request")
def cmd_improve_request(
    title: str = typer.Argument(..., help="Short summary of the improvement."),
    description: str = typer.Option("", "--desc", "-d", help="Details or motivation."),
    category: str = typer.Option("workflow", "--category", "-c", help="workflow|sizing|model|search|tools|lanes"),
) -> None:
    """Submit a user improvement request for Vanilla or your workflow."""
    item = add_improvement(
        title=title,
        description=description or title,
        source="user",
        category=category,
    )
    console.print(f"[green]Logged improvement #{item['id']}[/green] [{item['status']}]: {item['title']}")


@improve_app.command("list")
def cmd_improve_list(
    status: str | None = typer.Option(None, "--status", help="Filter by status."),
    source: str | None = typer.Option(None, "--source", help="Filter by source: user or observer."),
) -> None:
    """List user improvement requests and observer proposals."""
    items = list_improvements(status=status, source=source)
    if not items:
        console.print("[dim]No improvement items logged yet.[/dim]")
        return
    table = Table(title="Improvement Backlog (User Requests & Observer Proposals)")
    table.add_column("ID", justify="right", style="cyan")
    table.add_column("Source")
    table.add_column("Category")
    table.add_column("Status")
    table.add_column("Title", style="bold")
    table.add_column("Recommendation / Description")
    for it in items:
        table.add_row(
            str(it["id"]),
            it["source"],
            it["category"],
            it["status"],
            it["title"],
            it["recommendation"] or it["description"],
        )
    console.print(table)


@improve_app.command("accept")
def cmd_improve_accept(
    item_id: int = typer.Argument(..., help="Improvement ID to accept."),
    notes: str = typer.Option("", "--notes"),
) -> None:
    """Accept an improvement request or observer proposal."""
    item = update_improvement_status(item_id, "accepted", notes=notes)
    console.print(f"[green]Improvement #{item['id']} marked accepted.[/green]")


@improve_app.command("apply")
def cmd_improve_apply(
    item_id: int = typer.Argument(..., help="Improvement ID to mark applied."),
    notes: str = typer.Option("", "--notes"),
) -> None:
    """Mark an improvement as applied."""
    item = update_improvement_status(item_id, "applied", notes=notes)
    console.print(f"[green]Improvement #{item['id']} marked applied.[/green]")


@improve_app.command("dismiss")
def cmd_improve_dismiss(
    item_id: int = typer.Argument(..., help="Improvement ID to dismiss."),
    notes: str = typer.Option("", "--notes"),
) -> None:
    """Dismiss a proposal or request."""
    item = update_improvement_status(item_id, "dismissed", notes=notes)
    console.print(f"[yellow]Improvement #{item['id']} dismissed.[/yellow]")


if __name__ == "__main__":
    app()
