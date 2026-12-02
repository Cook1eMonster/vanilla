"""Vanilla MCP server: gives Claude Code and Gemini CLI a Clock, a Calculator,
a lightweight Librarian, Light Metrics inspection, and Improvement Requests.

Supports both `stdio` (easiest for Claude Code & Gemini CLI) and `streamable-http`
(shared local daemon across multiple lanes).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

from vanilla.accountant import (
    accounting_db_path,
    build_accounting_summary,
    log_allowance,
    log_expense,
    render_accounting_markdown,
)
from vanilla.benchmark import format_benchmark_summary
from vanilla.config import VanillaConfig, load_config, preset_for, save_config, vanilla_home
from vanilla.context_manager import evaluate_context_load, save_handoff_capsule
from vanilla.design_canvas import (
    MockupSpec,
    detect_animation_sequence,
    read_mockup_feedback,
    recommend_design_sites,
    render_kanban_board_html,
    write_mockup_artifact,
)
from vanilla.discovery import discover_hardware
from vanilla.factory_runner import save_project_blueprint
from vanilla.local_runners import (
    compute_optimal_runner_plan,
    decide_ci_routing,
    inspect_docker_status,
    probe_github_actions_quota,
    run_hourly_resource_check,
    sizing_plan_to_dict,
    sync_runners_with_throttle,
)
from vanilla.local_writer import discard_draft, draft_handoff, load_draft
from vanilla.metrics import metrics_db_path, record_tool_call, summarize_metrics
from vanilla.observer import add_improvement, ledger_db_path, list_improvements, observe_workflow
from vanilla.ops import inspect_production_ops, run_maintenance_check, setup_ops_service
from vanilla.researcher import ResearchDomain, build_research_strategy, run_research
from vanilla.resource_monitor import (
    diagnose_system_issues,
    evaluate_throttle,
    sample_system_resources,
    snapshot_to_dict,
)
from vanilla.safety import scan_for_secrets_and_pii
from vanilla.skills_manager import (
    render_active_skills_block,
    route_skills_for_task,
    search_skill_marketplaces,
)
from vanilla.studio import create_openspec_handoff, list_coordinator_inbox
from vanilla.tools.calculator import calculate as calc_expr
from vanilla.tools.clock import clock_diff as diff_clock
from vanilla.tools.clock import clock_now as now_clock
from vanilla.tools.external_librarian import external_librarian_for
from vanilla.tools.librarian import BuiltinLibrarian

INSTRUCTIONS = (
    "Vanilla Harness MCP Server (Librarian, Researcher, Accountant, Coordinator). "
    "Core posture: Be very concise, be brutally honest, if you don't know an answer just say so. "
    "Always use `clock_now`/`clock_diff` for time and durations, and `calculate` for ALL math, "
    "counts, percentages, and token calculations — never estimate in your head. "
    "Use Librarian tools to narrow large repos before reading full files. "
    "Whenever the user asks for research, OR you are unsure about an answer, OR external evidence "
    "will better align with the user's goals, call `research_topic` (or `research_plan` first). "
    "Use `accounting_report`, `accounting_log_expense`, and `accounting_log_allowance` for budgets, "
    "GitHub Actions minutes, token costs, and weekly subscription allowances. "
    "Use `improvement_request` when the user asks to improve the harness or workflow."
)


def _librarian_for(
    cfg: VanillaConfig,
    home: Path,
    *,
    shelf: str | None = None,
    project: str | None = None,
) -> BuiltinLibrarian | None:
    if cfg.tools.librarian_mode == "disabled":
        return None
    if shelf:
        shelf_path = cfg.tools.resolve_shelf_path(shelf)
        if not shelf_path:
            return None
        db = home / "librarian" / f"shelf-{shelf}.sqlite"
        return BuiltinLibrarian(shelf_path, db, is_shelf=True)
    target = cfg.get_project(project)
    if not target:
        return None
    db = cfg.librarian_db_path(target.name, home=home)
    if db is None:
        return None
    return BuiltinLibrarian(Path(target.path), db, preset=preset_for(target.project_type))


MCP_CORE_TOOLS: set[str] = {
    "clock_now",
    "clock_diff",
    "calculate",
    "search_code",
    "search_docs",
    "find_symbol",
    "research_topic",
    "context_check",
    "context_save_capsule",
    "studio_handoff_to_coordinator",
    "safety_check",
    "system_resources",
}

MCP_PROFILES: dict[str, set[str] | None] = {
    # ~12 sharp tools -> cuts upfront MCP schema token tax by ~70% on every Claude/Gemini session
    "core": MCP_CORE_TOOLS,
    "studio": MCP_CORE_TOOLS
    | {
        "design_inspiration",
        "design_create_mockup",
        "design_read_feedback",
        "studio_save_blueprint",
        "studio_kanban_board",
        "skills_route",
        "skills_search_marketplaces",
        "projects_list",
        "projects_switch",
    },
    "ops": MCP_CORE_TOOLS
    | {
        "accounting_report",
        "accounting_log_expense",
        "accounting_log_allowance",
        "ops_status",
        "ops_setup",
        "maintain_check",
        "hardware_benchmark",
        "system_diagnose",
        "runners_plan",
        "runners_ci_routing",
        "runners_sync_throttle",
        "projects_list",
        "projects_switch",
    },
    "full": None,  # all 42 tools
}

McpProfileName = Literal["core", "studio", "ops", "full"]


def build_mcp_server(
    cfg: VanillaConfig | None = None,
    home: Path | None = None,
    *,
    profile: McpProfileName = "full",
) -> FastMCP:
    resolved_home = home or vanilla_home()
    config = cfg or load_config(resolved_home)
    m_db = metrics_db_path(resolved_home)
    l_db = ledger_db_path(resolved_home)

    mcp = FastMCP(
        "vanilla",
        instructions=INSTRUCTIONS,
        host=config.tools.mcp_host,
        port=config.tools.mcp_port,
        stateless_http=True,
        json_response=True,
    )

    allowed_tools = MCP_PROFILES.get(profile)
    raw_tool_decorator = mcp.tool

    def _filtered_tool(*args, **kwargs):  # type: ignore[no-untyped-def]
        registrar = raw_tool_decorator(*args, **kwargs)

        def _wrap(fn):  # type: ignore[no-untyped-def]
            if allowed_tools is None or fn.__name__ in allowed_tools:
                return registrar(fn)
            return fn

        return _wrap

    mcp.tool = _filtered_tool  # type: ignore[method-assign]

    def _track(tool_name: str, query: str, hits: int, started: float) -> None:
        if config.metrics.enabled:
            record_tool_call(
                tool_name,
                query=query,
                hits=hits,
                ms=(time.monotonic() - started) * 1000.0,
                db_path=m_db,
            )

    @mcp.tool(description="Read the exact current date, time, weekday, and timezone from the host clock. Never guess the time.")
    def clock_now(timezone: str | None = None) -> str:
        t0 = time.monotonic()
        try:
            res = now_clock(timezone)
            _track("clock_now", timezone or "local", 1, t0)
            return json.dumps(res, indent=2)
        except Exception as exc:
            _track("clock_now", timezone or "local", 0, t0)
            return f"clock_now error: {exc}"

    @mcp.tool(description="Compute exact elapsed duration between two ISO-8601 timestamps (or from start_iso until now).")
    def clock_diff(start_iso: str, end_iso: str | None = None) -> str:
        t0 = time.monotonic()
        try:
            res = diff_clock(start_iso, end_iso)
            _track("clock_diff", f"{start_iso}..{end_iso or 'now'}", 1, t0)
            return json.dumps(res, indent=2)
        except Exception as exc:
            _track("clock_diff", start_iso, 0, t0)
            return f"clock_diff error: {exc}"

    @mcp.tool(
        description="Deterministic safe calculator for ALL arithmetic, percentages, durations, counts, and stats. "
        "Supports + - * / // % **, pi, e, abs, round, min, max, sum, sqrt, ceil, floor, log, mean, median, pct(part, total)."
    )
    def calculate(expression: str) -> str:
        t0 = time.monotonic()
        try:
            res = calc_expr(expression)
            _track("calculate", expression, 1, t0)
            return json.dumps(res, indent=2)
        except Exception as exc:
            _track("calculate", expression, 0, t0)
            return f"calculate error: {exc}"

    # GPU Librarian (librarian-mcp), used only in `external` mode. Each Librarian tool below asks it
    # first and falls back to the built-in keyword index whenever it has no answer for this project.
    external = external_librarian_for(config)

    def _forward(
        tool_name: str,
        arguments: dict[str, object],
        label: str,
        started: float,
        *,
        shelf: str | None = None,
        project: str | None = None,
    ) -> str | None:
        if external is None:
            return None
        target_repo = shelf or project
        if target_repo and target_repo not in external.health().repos:
            return None  # the server has no collection by that name: use the built-in isolated DB
        text = external.call(tool_name, arguments, repo=target_repo)
        if text is not None:
            _track(tool_name, f"gpu:{label}", 1, started)
        return text

    @mcp.tool(description="Search indexed code files for the active project (or pass project='<name>' for another repo's isolated library). Excludes tests by default.")
    def search_code(
        query: str,
        exclude_tests: bool = True,
        limit: int | None = None,
        project: str | None = None,
    ) -> str:
        t0 = time.monotonic()
        forwarded = _forward(
            "search_code",
            {"query": query, "exclude_tests": exclude_tests, "limit": limit},
            query,
            t0,
            project=project,
        )
        if forwarded is not None:
            return forwarded
        lib = _librarian_for(config, resolved_home, project=project)
        if not lib:
            return "Librarian is disabled or no project is configured. Read files directly."
        hits = lib.search_files(query, kinds=("app", "test"), exclude_tests=exclude_tests, limit=limit)
        _track("search_code", query, len(hits), t0)
        return json.dumps(hits, indent=2) if hits else "No matching code found."

    @mcp.tool(
        description="Search indexed documentation/specs for the active project (or project='<name>'), OR an isolated Librarian reference shelf "
        "(pass shelf='web-guidance' for on-demand excerpts of the 212-page Modern Web Guidance without bloating context)."
    )
    def search_docs(
        query: str,
        shelf: str | None = None,
        limit: int | None = None,
        project: str | None = None,
    ) -> str:
        t0 = time.monotonic()
        forwarded = _forward(
            "search_docs",
            {"query": query, "limit": limit},
            f"shelf:{shelf}:{query}" if shelf else query,
            t0,
            shelf=shelf,
            project=project,
        )
        if forwarded is not None:
            return forwarded
        lib = _librarian_for(config, resolved_home, shelf=shelf, project=project)
        if not lib:
            if shelf:
                return f"Librarian shelf '{shelf}' is not installed/configured on disk."
            return "Librarian is disabled or no project is configured. Read files directly."
        hits = lib.search_files(query, kinds=("doc", "spec"), exclude_tests=False, limit=limit)
        label = f"shelf:{shelf}:{query}" if shelf else query
        _track("search_docs", label, len(hits), t0)
        return json.dumps(hits, indent=2) if hits else "No matching docs or specs found."

    @mcp.tool(description="Search git commit history to learn why code or safeguards exist.")
    def search_history(query: str, limit: int = 8, project: str | None = None) -> str:
        t0 = time.monotonic()
        forwarded = _forward("search_history", {"query": query, "limit": limit}, query, t0, project=project)
        if forwarded is not None:
            return forwarded
        lib = _librarian_for(config, resolved_home, project=project)
        if not lib:
            return "Librarian is disabled or no project is configured."
        hits = lib.search_history(query, limit=limit)
        _track("search_history", query, len(hits), t0)
        return json.dumps(hits, indent=2) if hits else "No matching commits found."

    @mcp.tool(description="Find exact definition sites for a function, class, or heading name.")
    def find_symbol(name: str, limit: int = 12, project: str | None = None) -> str:
        t0 = time.monotonic()
        forwarded = _forward("find_symbol", {"name": name}, name, t0, project=project)
        if forwarded is not None:
            return forwarded
        lib = _librarian_for(config, resolved_home, project=project)
        if not lib:
            return "Librarian is disabled or no project is configured."
        hits = lib.find_symbol(name, limit=limit)
        _track("find_symbol", name, len(hits), t0)
        return json.dumps(hits, indent=2) if hits else f"Symbol '{name}' not found."

    @mcp.tool(description="Return the symbol/heading outline of a file with line numbers.")
    def file_outline(path: str, project: str | None = None) -> str:
        t0 = time.monotonic()
        forwarded = _forward("file_outline", {"path": path}, path, t0, project=project)
        if forwarded is not None:
            return forwarded
        lib = _librarian_for(config, resolved_home, project=project)
        if not lib:
            return "Librarian is disabled or no project is configured."
        hits = lib.file_outline(path)
        _track("file_outline", path, len(hits), t0)
        return json.dumps(hits, indent=2) if hits else f"No outline entries for '{path}'."

    @mcp.tool(description="List files that most frequently change together with a given path in git history.")
    def related_files(path: str, limit: int = 8, project: str | None = None) -> str:
        t0 = time.monotonic()
        forwarded = _forward("related_files", {"path": path}, path, t0, project=project)
        if forwarded is not None:
            return forwarded
        lib = _librarian_for(config, resolved_home, project=project)
        if not lib:
            return "Librarian is disabled or no project is configured."
        hits = lib.related_files(path, limit=limit)
        _track("related_files", path, len(hits), t0)
        return json.dumps(hits, indent=2) if hits else f"No co-change history found for '{path}'."

    @mcp.tool(description="Incrementally re-index the active project (or project='<name>') or a named Librarian shelf (e.g. shelf='web-guidance').")
    def refresh_index(shelf: str | None = None, project: str | None = None) -> str:
        t0 = time.monotonic()
        lib = _librarian_for(config, resolved_home, shelf=shelf, project=project)
        if not lib:
            return f"Librarian {'shelf ' + repr(shelf) if shelf else 'project'} is not configured or missing on disk."
        stats: dict[str, object] = dict(lib.refresh())
        # The built-in index is always refreshed (it is the fallback); the GPU Librarian too when in use.
        gpu_answer = _forward("refresh_index", {}, shelf or project or "project", t0, shelf=shelf, project=project)
        if gpu_answer is not None:
            stats["gpu_librarian"] = gpu_answer
        _track("refresh_index", shelf or project or "project", int(stats["indexed"]), t0)  # type: ignore[call-overload]
        return json.dumps(stats, indent=2)

    @mcp.tool(description="Show Librarian index status for the active project, all registered projects (each isolated), and shared reference shelves.")
    def index_status() -> str:
        t0 = time.monotonic()
        lib = _librarian_for(config, resolved_home)
        proj_status = lib.status() if lib else {"indexed": False, "librarian_mode": config.tools.librarian_mode}
        all_projects: dict[str, object] = {}
        for pname, pcfg in config.projects.items():
            plib = _librarian_for(config, resolved_home, project=pname)
            all_projects[pname] = {
                "active": pname == config.active_project,
                "path": pcfg.path,
                "db": str(config.librarian_db_path(pname, home=resolved_home) or ""),
                **(plib.status() if plib else {"indexed": False}),
            }
        shelves_status: dict[str, object] = {}
        for s_name, s_cfg in config.tools.shelves.items():
            s_lib = _librarian_for(config, resolved_home, shelf=s_name)
            shelves_status[s_name] = (
                {**s_lib.status(), "description": s_cfg.description}
                if s_lib
                else {"indexed": False, "available_on_disk": False, "description": s_cfg.description}
            )
        report: dict[str, object] = {"project": proj_status, "shelves": shelves_status}
        if external is not None:
            server = external.health()
            report["gpu_librarian"] = {
                "running": server.reachable,
                "detail": server.detail,
                "collections": server.repos,
                "engine": server.engine,
                "answers_for_this_project": server.reachable and external.serves_project(),
                "otherwise": "built-in keyword search answers",
            }
        _track("index_status", "", 1, t0)
        report["active_project"] = config.active_project
        report["projects"] = all_projects
        return json.dumps(report, indent=2)

    @mcp.tool(description="Return measured light workflow metrics for the last N days (runs, retries, context fill, tool usage).")
    def metrics_summary(days: int = 7) -> str:
        t0 = time.monotonic()
        summary = summarize_metrics(days=days, db_path=m_db)
        _track("metrics_summary", str(days), 1, t0)
        return json.dumps(summary, indent=2)

    @mcp.tool(description="Log a user improvement request for the Vanilla harness or workflow.")
    def improvement_request(title: str, description: str, category: str = "workflow") -> str:
        t0 = time.monotonic()
        item = add_improvement(
            title=title,
            description=description,
            source="user",
            category=category,
            db_path=l_db,
        )
        _track("improvement_request", title, 1, t0)
        return json.dumps(item, indent=2)

    @mcp.tool(description="List logged user improvement requests and observer-proposed improvements.")
    def improvement_list(status: str | None = None) -> str:
        t0 = time.monotonic()
        items = list_improvements(status=status, db_path=l_db)
        _track("improvement_list", status or "all", len(items), t0)
        return json.dumps(items, indent=2)

    @mcp.tool(
        description="Plan a search strategy BEFORE searching: classifies the domain (software, medical, "
        "science, engineering, legal, finance, general), selects Google + authoritative portals "
        "(GitHub/StackOverflow/YouTube, PubMed, arXiv, etc.), and crafts 2-4 targeted queries."
    )
    def research_plan(
        topic: str,
        domain: str = "auto",
        goal_context: str = "",
    ) -> str:
        t0 = time.monotonic()
        try:
            dom = ResearchDomain(domain)
        except ValueError:
            dom = ResearchDomain.AUTO
        strat = build_research_strategy(
            topic,
            domain=dom,
            goal_context=goal_context,
            max_rounds=config.researcher.max_rounds,
            max_results=config.researcher.max_results,
            profession_hint=config.researcher.profession,
            custom_portals=config.researcher.custom_portals,
        )
        _track("research_plan", topic, len(strat.queries), t0)
        return json.dumps(
            {
                "topic": strat.topic,
                "domain": strat.domain.value,
                "rationale": strat.rationale,
                "portals": strat.portals,
                "queries": strat.queries,
                "max_rounds": strat.max_rounds,
            },
            indent=2,
        )

    @mcp.tool(
        description="Employ the Researcher whenever the user asks, when you are unsure about an answer, "
        "or when external evidence will better align with the user's goals. Plans a strategy first, "
        "searches Google + domain portals (dev forums/YouTube, PubMed, arXiv, etc.), eyeballs results, "
        "retries if weak without going too far, and returns a concise cited brief."
    )
    def research_topic(
        topic: str,
        domain: str = "auto",
        goal_context: str = "",
        max_rounds: int | None = None,
    ) -> str:
        if not config.researcher.enabled:
            return "Researcher is disabled in Vanilla config."
        try:
            dom = ResearchDomain(domain)
        except ValueError:
            dom = ResearchDomain.AUTO
        res = run_research(
            topic,
            cfg=config,
            domain=dom,
            goal_context=goal_context,
            max_rounds=max_rounds,
            home=resolved_home,
        )
        return res["brief_markdown"]

    @mcp.tool(
        description="Get the current monthly accounting report: subscriptions, GitHub Actions minutes, "
        "token usage, current month spend, monthly budget remaining, projected month-end spend, and weekly allowances."
    )
    def accounting_report(month: str | None = None, skip_gh: bool = False) -> str:
        t0 = time.monotonic()
        summary = build_accounting_summary(config, month=month, skip_gh=skip_gh, home=resolved_home)
        _track("accounting_report", month or "current", 1, t0)
        return render_accounting_markdown(summary)

    @mcp.tool(description="Log a variable or one-off expense (API charges, cloud bill, CI overage, etc.) to the Accountant ledger.")
    def accounting_log_expense(
        amount: float,
        description: str,
        provider: str = "other",
        category: str = "other",
    ) -> str:
        t0 = time.monotonic()
        rec = log_expense(
            amount=amount,
            description=description,
            provider=provider,
            category=category,
            currency=config.accountant.currency,
            db_path=accounting_db_path(resolved_home),
        )
        _track("accounting_log_expense", description, 1, t0)
        return json.dumps(rec, indent=2)

    @mcp.tool(description="Record a user-reported weekly subscription allowance reading (e.g. claude 65%).")
    def accounting_log_allowance(provider: str, used_pct: float, note: str = "") -> str:
        t0 = time.monotonic()
        try:
            rec = log_allowance(
                provider=provider,
                used_pct=used_pct,
                note=note,
                db_path=accounting_db_path(resolved_home),
            )
            _track("accounting_log_allowance", f"{provider}:{used_pct}", 1, t0)
            return json.dumps(rec, indent=2)
        except Exception as exc:
            _track("accounting_log_allowance", provider, 0, t0)
            return f"accounting_log_allowance error: {exc}"

    @mcp.tool(
        description="Inspect mature-project production readiness (CI, Dependabot, Sentry, Resend, Domain/HTTPS) "
        "and show what the AI agent handles vs the owner's 1-2 click steps."
    )
    def ops_status() -> str:
        t0 = time.monotonic()
        items = inspect_production_ops(config)
        _track("ops_status", "", len(items), t0)
        return json.dumps([item.__dict__ for item in items], indent=2)

    @mcp.tool(
        description="Generate production ops config or plain-English setup guide for a mature project "
        "(service: 'ci', 'dependabot', 'sentry', 'resend', or 'domain'). Set apply_files=true to write CI/Dependabot directly into the repo."
    )
    def ops_setup(service: str, apply_files: bool = False) -> str:
        t0 = time.monotonic()
        try:
            res = setup_ops_service(config, service, apply_files=apply_files, home=resolved_home)
            _track("ops_setup", service, 1, t0)
            return json.dumps(res, indent=2)
        except Exception as exc:
            _track("ops_setup", service, 0, t0)
            return f"ops_setup error: {exc}"

    @mcp.tool(description="Check hardware, disk, RAM, Docker leftovers, CLI health, and Librarian shelf freshness.")
    def maintain_check(apply: bool = False) -> str:
        t0 = time.monotonic()
        findings = run_maintenance_check(config, apply=apply, home=resolved_home)
        _track("maintain_check", "apply" if apply else "check", len(findings), t0)
        return json.dumps([f.__dict__ for f in findings], indent=2)

    @mcp.tool(
        description="Select the always-loaded `software-engineer` core skill plus at most 2 task-relevant skills "
        "so weekly allowance tokens are never wasted on irrelevant instructions."
    )
    def skills_route(task: str) -> str:
        t0 = time.monotonic()
        active = route_skills_for_task(task)
        _track("skills_route", task, len(active), t0)
        return render_active_skills_block(active)

    @mcp.tool(
        description="Search Anthropic's Claude plugin/skill marketplace and Google's Gemini CLI skill/extension catalogs for new skills."
    )
    def skills_search_marketplaces(query: str) -> str:
        t0 = time.monotonic()
        res = search_skill_marketplaces(query, cfg=config, home=resolved_home)
        total = len(res["anthropic_marketplace"]) + len(res["google_marketplace"])
        _track("skills_search_marketplaces", query, total, t0)
        return json.dumps(res, indent=2)

    @mcp.tool(
        description="Check whether a session's token count is inside the 20%-40% sweet spot or needs seamless rotation to a fresh window."
    )
    def context_check(tokens_used: int, model_key: str | None = None, compacted: bool = False) -> str:
        t0 = time.monotonic()
        st = evaluate_context_load(config, tokens_used, model_key=model_key, compacted=compacted)
        _track("context_check", f"{st.model_key}:{st.pct}%", 1, t0)
        return json.dumps(st.__dict__, indent=2)

    @mcp.tool(
        description="Save a compact <=80-line clock-stamped handoff capsule so the user can seamlessly continue in a fresh window at low context."
    )
    def context_save_capsule(
        role: str,
        goal: str,
        decisions: list[str],
        next_step: str,
        active_skills: list[str] | None = None,
        files_touched: list[str] | None = None,
    ) -> str:
        t0 = time.monotonic()
        path = save_handoff_capsule(
            role=role,
            goal=goal,
            decisions=decisions,
            next_step=next_step,
            active_skills=active_skills,
            files_touched=files_touched,
            home=resolved_home,
        )
        _track("context_save_capsule", role, 1, t0)
        return json.dumps({"capsule_path": str(path), "resume_command": "vanilla home --resume"}, indent=2)

    @mcp.tool(
        description=(
            "Compile an agreed Studio idea into clean OpenSpec (proposal.md + atomic 20%-40% tasks.md) and drop it "
            "into the background Coordinator's inbox. Pass `summary` and `tasks`, or a `draft_id` from "
            "`studio_draft_handoff` once the user has agreed to that draft (then `summary`, `tasks` and `non_goals` "
            "are only needed for a part you are correcting)."
        )
    )
    def studio_handoff_to_coordinator(
        slug: str,
        title: str,
        summary: str = "",
        tasks: list[str] | None = None,
        non_goals: list[str] | None = None,
        write_to_repo: bool = False,
        draft_id: str = "",
    ) -> str:
        t0 = time.monotonic()
        written_by = "agent"
        if draft_id:
            draft = load_draft(draft_id, home=resolved_home)
            if draft is None:
                return json.dumps(
                    {"ok": False, "reason": f"No draft `{draft_id}` is waiting. Pass `summary` and `tasks` instead."},
                    indent=2,
                )
            corrected = bool(summary.strip() or tasks or non_goals is not None)
            summary = summary.strip() or draft.summary
            tasks = tasks or draft.tasks
            non_goals = draft.non_goals if non_goals is None else non_goals
            written_by = f"{draft.written_by} (corrected by the Studio agent)" if corrected else draft.written_by
        if not summary.strip() or not tasks:
            return json.dumps(
                {"ok": False, "reason": "A hand-off needs a `summary` and at least one task (or a `draft_id`)."},
                indent=2,
            )
        ticket = create_openspec_handoff(
            config,
            slug=slug,
            title=title,
            summary=summary,
            tasks=tasks,
            non_goals=non_goals,
            write_to_repo=write_to_repo,
            written_by=written_by,
            home=resolved_home,
        )
        if draft_id:
            discard_draft(draft_id, home=resolved_home)
        _track("studio_handoff_to_coordinator", slug, len(tasks), t0)
        return json.dumps(ticket, indent=2)

    if config.studio_writer.enabled:

        @mcp.tool(
            description=(
                "Have the model running on this computer draft the hand-off note from this Studio conversation, "
                "instead of writing it yourself. `title` names the agreed idea; `focus` is one optional line saying "
                "which part of the conversation it covers. Nothing is sent to the Coordinator: show the draft to the "
                "user, then call `studio_handoff_to_coordinator` with its `draft_id`. If `ok` is false, write the "
                "note yourself."
            )
        )
        def studio_draft_handoff(slug: str, title: str, focus: str = "") -> str:
            t0 = time.monotonic()
            result = draft_handoff(config, slug=slug, title=title, focus=focus, home=resolved_home)
            _track("studio_draft_handoff", slug, 1 if result.ok else 0, t0)
            if not result.ok or result.draft is None:
                return json.dumps(
                    {
                        "ok": False,
                        "reason": result.reason,
                        "next": "Tell the user in one line, then write the hand-off yourself with "
                        "`studio_handoff_to_coordinator(slug, title, summary, tasks)`.",
                    },
                    indent=2,
                )
            draft = result.draft
            return json.dumps(
                {
                    "ok": True,
                    "draft_id": draft.draft_id,
                    "written_by": draft.written_by,
                    "title": draft.title,
                    "summary": draft.summary,
                    "tasks": draft.tasks,
                    "non_goals": draft.non_goals,
                    "next": "Show this draft to the user and check it against what was agreed. On their yes, call "
                    "`studio_handoff_to_coordinator(slug, title, draft_id=...)`; pass `summary`, `tasks` or "
                    "`non_goals` only for a part that needs correcting.",
                },
                indent=2,
            )

    @mcp.tool(description="List OpenSpec handoff tickets waiting in the active project's background Coordinator inbox.")
    def coordinator_inbox(status: str | None = None) -> str:
        t0 = time.monotonic()
        tickets = list_coordinator_inbox(status=status, cfg=config, home=resolved_home)
        _track("coordinator_inbox", status or "all", len(tickets), t0)
        return json.dumps(tickets, indent=2)

    @mcp.tool(
        description="Recommend at most 3 curated UI design inspiration sites (Dribbble + up to 2 topic-matched picks). Never overwhelm the user with more than 3."
    )
    def design_inspiration(topic: str = "") -> str:
        t0 = time.monotonic()
        sites = recommend_design_sites(topic)
        _track("design_inspiration", topic or "default", len(sites), t0)
        return json.dumps(sites, indent=2)

    @mcp.tool(
        description="Create a Figma-style interactive browser mockup HTML (with optional numbered 01/02/03... image-sequence animation previewer). "
        "Returns the artifact paths and the exact `vanilla design mockup ... --serve` command so the user gets a clickable local link to reflect, drag, draw, and pin notes."
    )
    def design_create_mockup(
        slug: str,
        title: str,
        goal: str,
        animation_dir: str | None = None,
        motion_description: str = "",
        fps: int = 4,
        effect: str = "fade",
    ) -> str:
        t0 = time.monotonic()
        try:
            anim = (
                detect_animation_sequence(
                    Path(animation_dir),
                    motion_description=motion_description,
                    fps=fps,
                    effect=effect,
                )
                if animation_dir
                else None
            )
            spec = MockupSpec(slug=slug, title=title, goal=goal, animation=anim)
            paths = write_mockup_artifact(spec, home=resolved_home, project_slug=config.project_slug())
            _track("design_create_mockup", slug, 1, t0)
            return json.dumps(
                {
                    **paths,
                    "frames_loaded": len(anim.frames) if anim else 0,
                    "serve_command": f'vanilla design mockup {spec.slug} "{title}" --goal "{goal}" --serve',
                    "note": "Visual design reflection takes human time. Wait until the user clicks 'Save Feedback for Agent', then call `design_read_feedback`.",
                },
                indent=2,
            )
        except Exception as exc:
            _track("design_create_mockup", slug, 0, t0)
            return f"design_create_mockup error: {exc}"

    @mcp.tool(
        description="Read saved user feedback (moved/resized blocks, numbered annotation pins, reflection & motion notes) from a Vanilla Studio browser mockup."
    )
    def design_read_feedback(slug: str) -> str:
        t0 = time.monotonic()
        fb = read_mockup_feedback(slug, home=resolved_home, project_slug=config.project_slug())
        _track("design_read_feedback", slug, 1 if fb.get("has_feedback") else 0, t0)
        return json.dumps(fb, indent=2)

    @mcp.tool(
        description="Save the reconciled project blueprint: Main Goal -> Desired Functionalities -> Reasonable MVP vs Deferred -> Mockup slugs."
    )
    def studio_save_blueprint(
        goal: str,
        desired_features: list[str],
        mvp_features: list[str],
        deferred_features: list[str] | None = None,
        mockup_slugs: list[str] | None = None,
    ) -> str:
        t0 = time.monotonic()
        proj_name = config.project.name if config.project else "New Project"
        res = save_project_blueprint(
            project_name=proj_name,
            goal=goal,
            desired_features=desired_features,
            mvp_features=mvp_features,
            deferred_features=deferred_features,
            mockup_slugs=mockup_slugs,
            project_slug=config.project_slug(),
            home=resolved_home,
        )
        _track("studio_save_blueprint", proj_name, len(mvp_features), t0)
        return json.dumps(res, indent=2)

    @mcp.tool(
        description="Generate the live visual Roadmap & Kanban Board HTML (Studio OpenSpec Inbox | Atomic Lane Queues | Shipped/Done)."
    )
    def studio_kanban_board() -> str:
        t0 = time.monotonic()
        board = render_kanban_board_html(config, home=resolved_home)
        inbox = list_coordinator_inbox(status="pending", home=resolved_home)
        _track("studio_kanban_board", str(board), len(inbox), t0)
        return json.dumps(
            {
                "board_html": str(board),
                "pending_openspec_tickets": len(inbox),
                "serve_command": "vanilla studio board --serve",
            },
            indent=2,
        )

    @mcp.tool(
        description="Scan the project repository for accidentally exposed API keys, hardcoded passwords, private keys, tracked `.env` files, real emails, phone numbers, or medical/personal data before committing or pushing."
    )
    def safety_check(
        path: str | None = None,
        include_pii_warnings: bool = True,
        strict: bool = False,
    ) -> str:
        t0 = time.monotonic()
        target = Path(path) if path else (Path(config.project.path) if config.project else Path.cwd())
        res = scan_for_secrets_and_pii(
            target, include_pii_warnings=include_pii_warnings, strict=strict
        )
        _track("safety_check", str(target), len(res["findings"]), t0)
        return json.dumps(res, indent=2)

    @mcp.tool(
        description="Run the fast (~0.3s) Swiss-clock hardware & Librarian feasibility benchmark (FTS5 latency, GPU/CPU vector throughput, disk I/O) and select the optimal non-degrading Librarian profile."
    )
    def hardware_benchmark() -> str:
        t0 = time.monotonic()
        anchor = Path(config.project.path) if (config.project and Path(config.project.path).is_dir()) else Path.cwd()
        hw = discover_hardware(anchor, run_benchmark=True)
        res = format_benchmark_summary(hw.benchmark) if hw.benchmark else {}
        _track("hardware_benchmark", hw.recommended_librarian_profile.value, 1, t0)
        return json.dumps(res, indent=2)

    @mcp.tool(
        description="Inspect live host CPU, RAM, GPU utilization/VRAM/temperature, top running processes, Auto-Throttle (Gaming Mode) state, and system diagnostics."
    )
    def system_resources() -> str:
        t0 = time.monotonic()
        anchor = Path(config.project.path) if (config.project and Path(config.project.path).is_dir()) else Path.cwd()
        snap = sample_system_resources(config.resource_guard, disk_path=anchor, home=resolved_home)
        decision = evaluate_throttle(
            snap, config.resource_guard, base_workers=config.hardware.recommended_test_workers
        )
        issues = diagnose_system_issues(snap, config.resource_guard)
        _track("system_resources", decision.state, len(issues), t0)
        return json.dumps(snapshot_to_dict(snap, decision, issues), indent=2)

    @mcp.tool(
        description="Run Task-Manager diagnostics to flag runaway/high-CPU processes, RAM/swap pressure, GPU overheating, zombie processes, or low disk space."
    )
    def system_diagnose() -> str:
        t0 = time.monotonic()
        snap = sample_system_resources(config.resource_guard, home=resolved_home)
        issues = diagnose_system_issues(snap, config.resource_guard)
        _track("system_diagnose", "issues", len(issues), t0)
        return json.dumps([i.__dict__ for i in issues], indent=2)

    @mcp.tool(
        description="Compute hardware-optimal local Docker GitHub Actions runner count, CPU/RAM container limits, and Docker availability."
    )
    def runners_plan() -> str:
        t0 = time.monotonic()
        hw = discover_hardware(run_benchmark=False)
        docker_st = inspect_docker_status()
        plan = compute_optimal_runner_plan(
            hw,
            docker_installed=docker_st.installed,
            docker_daemon_running=docker_st.daemon_running,
        )
        _track("runners_plan", str(plan.recommended_count), 1, t0)
        return json.dumps(sizing_plan_to_dict(plan), indent=2)

    @mcp.tool(
        description="Run one closed-loop Resource Monitor -> Local Docker Runners auto-throttle sync (pauses Vanilla runners when gaming/busy, throttles CPUs on high load, unpauses when PC is free)."
    )
    def runners_sync_throttle(dry_run: bool = True) -> str:
        t0 = time.monotonic()
        anchor = Path(config.project.path) if (config.project and Path(config.project.path).is_dir()) else Path.cwd()
        snap = sample_system_resources(config.resource_guard, disk_path=anchor, home=resolved_home)
        decision = evaluate_throttle(
            snap, config.resource_guard, base_workers=config.hardware.recommended_test_workers
        )
        res = sync_runners_with_throttle(config, decision, dry_run=dry_run)
        _track("runners_sync_throttle", decision.state, len(res["actions"]), t0)
        return json.dumps(res, indent=2)

    @mcp.tool(
        description="Run the once-per-hour Resource Monitor + Docker Runner disable/re-enable check (uses cheap Claude Haiku / Gemini Flash-Lite only when issues or state changes occur)."
    )
    def runners_hourly_check(skip_agent: bool = True, dry_run: bool = True) -> str:
        t0 = time.monotonic()
        res = run_hourly_resource_check(
            config, skip_agent=skip_agent, dry_run=dry_run, home=resolved_home
        )
        _track("runners_hourly_check", res["state"], len(res["actions"]), t0)
        return json.dumps(res, indent=2)

    @mcp.tool(
        description="Check live GitHub Actions quota (adapts automatically to Free/Pro/Team upgrades or GitHub policy changes) and decide whether CI should use GitHub's cloud allowance or fall back to local Docker runners."
    )
    def runners_ci_routing() -> str:
        t0 = time.monotonic()
        quota = probe_github_actions_quota(config)
        routing = decide_ci_routing(config, quota, home=resolved_home)
        _track("runners_ci_routing", routing.target, 1, t0)
        return json.dumps({"quota": quota.__dict__, "routing": routing.__dict__}, indent=2)

    @mcp.tool(
        description="List all registered Vanilla projects/repos (each has its own isolated Librarian SQLite database, lanes, Studio & inbox)."
    )
    def projects_list() -> str:
        t0 = time.monotonic()
        items = [
            {
                "name": p.name,
                "active": p.name == config.active_project,
                "path": p.path,
                "project_type": p.project_type.value,
                "stack": p.stack,
                "lanes": [ln.name for ln in p.lanes],
                "librarian_db": str(config.librarian_db_path(p.name, home=resolved_home) or ""),
            }
            for p in config.list_projects()
        ]
        _track("projects_list", "", len(items), t0)
        return json.dumps({"active_project": config.active_project, "projects": items}, indent=2)

    @mcp.tool(
        description="Switch Vanilla's active project (switches isolated Librarian DB, lanes, Studio mockups, and Coordinator inbox)."
    )
    def projects_switch(name: str) -> str:
        t0 = time.monotonic()
        try:
            switched = config.use_project(name)
            save_config(config, home=resolved_home)
            _track("projects_switch", switched.name, 1, t0)
            return json.dumps(
                {
                    "active_project": switched.name,
                    "path": switched.path,
                    "librarian_db": str(config.librarian_db_path(switched.name, home=resolved_home) or ""),
                    "lanes": [ln.name for ln in switched.lanes],
                },
                indent=2,
            )
        except KeyError as exc:
            _track("projects_switch", name, 0, t0)
            return f"projects_switch error: {exc}"

    @mcp.tool(description="Analyze recent light metrics and propose concrete workflow improvements.")
    def workflow_observe(days: int = 14) -> str:
        t0 = time.monotonic()
        report = observe_workflow(config, days=days, home=resolved_home, persist=True)
        _track("workflow_observe", str(days), len(report["observations"]), t0)
        return json.dumps(report, indent=2)

    mcp.tool = raw_tool_decorator  # type: ignore[method-assign]
    return mcp


def serve_mcp(
    transport: Literal["stdio", "streamable-http"] = "stdio",
    home: Path | None = None,
    *,
    profile: McpProfileName = "core",
) -> None:
    mcp = build_mcp_server(home=home, profile=profile)
    mcp.run(transport=transport)
