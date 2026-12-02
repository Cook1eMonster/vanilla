"""Weekly routines: Head Librarian housekeeping, read-only Coordinator Site Check,
and cross-platform OS scheduler generators (systemd/cron/Windows Task Scheduler).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

from vanilla.accountant import build_accounting_summary, render_accounting_markdown
from vanilla.agents.base import AgentRunRequest, RunMode
from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, VanillaConfig, vanilla_home
from vanilla.governance import (
    CONCLUSION_HEADING,
    detect_accountant_gaps,
    detect_librarian_gaps,
    detect_researcher_gaps,
    gaps_sidecar_path,
    persist_and_render_gaps,
    run_ceo_review,
)
from vanilla.lanes import lane_status
from vanilla.metrics import metrics_db_path, summarize_metrics
from vanilla.observer import observe_workflow
from vanilla.researcher import ResearchDomain, SearchProvider, run_research
from vanilla.safety import scan_for_secrets_and_pii
from vanilla.tools.clock import clock_now
from vanilla.tools.librarian import BuiltinLibrarian

CRLF_ALLOWED_EXTS = {".ps1", ".bat", ".cmd"}


def reports_dir(home: Path | None = None) -> Path:
    d = (home or vanilla_home()) / "reports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def deterministic_health_check(repo_path: Path) -> str:
    """Fast, read-only deterministic project health X-ray (line endings, BOM, broken doc paths, large files)."""
    crlf_files: list[str] = []
    bom_files: list[str] = []
    large_files: list[tuple[str, int]] = []
    broken_doc_refs: list[tuple[str, str]] = []
    skip_dirs = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", ".vanilla"}

    path_ref_re = re.compile(r"`([A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8})`")

    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fname in files:
            full = Path(root) / fname
            rel = full.relative_to(repo_path).as_posix()
            try:
                size = full.stat().st_size
            except OSError:
                continue
            if size > 500 * 1024:
                large_files.append((rel, size // 1024))
                continue
            try:
                raw = full.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:1024]:
                continue  # binary
            if raw.startswith(b"\xef\xbb\xbf"):
                bom_files.append(rel)
            if b"\r\n" in raw and full.suffix.lower() not in CRLF_ALLOWED_EXTS:
                crlf_files.append(rel)
            if full.suffix.lower() == ".md":
                text = raw.decode("utf-8", errors="replace")
                for ref in path_ref_re.findall(text):
                    if "/" in ref and not ref.startswith(("http", "file", "/")):
                        if not (repo_path / ref).exists():
                            broken_doc_refs.append((rel, ref))

    lines = [f"# Health X-Ray: {repo_path.name}", ""]
    lines.append(f"## [may fix] CRLF line endings ({len(crlf_files)})")
    lines += [f"- `{p}`" for p in crlf_files[:20]] or ["- none"]
    lines.append("")
    lines.append(f"## [may fix] UTF-8 BOM ({len(bom_files)})")
    lines += [f"- `{p}`" for p in bom_files[:20]] or ["- none"]
    lines.append("")
    lines.append(f"## [may fix] Possibly broken paths in Markdown ({len(broken_doc_refs)})")
    lines += [f"- `{doc}` references missing `{ref}`" for doc, ref in broken_doc_refs[:20]] or ["- none"]
    lines.append("")
    lines.append(f"## [report only] Large files > 500 KB ({len(large_files)})")
    lines += [f"- `{p}` ({kb} KB)" for p, kb in sorted(large_files, key=lambda x: -x[1])[:15]] or ["- none"]
    return "\n".join(lines) + "\n"


def gather_site_facts(cfg: VanillaConfig, *, home: Path | None = None) -> str:
    """Strictly read-only deterministic site-facts collector (no LLM)."""
    resolved_home = home or vanilla_home()
    now = clock_now()
    proj = cfg.project
    anchor = Path(proj.path) if (proj and Path(proj.path).exists()) else Path.home()
    du = shutil.disk_usage(str(anchor))
    free_gb = du.free / (1024**3)
    total_gb = du.total / (1024**3)
    vm = psutil.virtual_memory()
    ram_free = vm.available / (1024**3)
    ram_total = vm.total / (1024**3)

    summary = summarize_metrics(days=7, db_path=metrics_db_path(resolved_home))
    obs = observe_workflow(cfg, days=14, home=resolved_home, persist=True)

    lines = [
        f"# Site Facts — {proj.name if proj else 'Vanilla'}, {now['local_human']}",
        "",
        "## 1. Workstation Vitals",
        f"- Disk: {free_gb:.1f} GB free of {total_gb:.1f} GB" + ("  **LOW**" if free_gb < cfg.metrics.disk_warn_free_gb else ""),
        f"- RAM: {ram_free:.1f} GB available of {ram_total:.1f} GB",
    ]

    # Best-effort Docker check
    try:
        proc = subprocess.run(
            ["docker", "system", "df", "--format", "{{.Type}}\t{{.Size}}\t{{.Reclaimable}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parts = [ln.split("\t") for ln in proc.stdout.strip().splitlines()]
            lines.append("- Docker: " + "; ".join(f"{p[0]} {p[1]} (reclaimable {p[2]})" for p in parts if len(p) == 3))
    except Exception:
        lines.append("- Docker: not running or not installed")

    lines += ["", "## 2. Lanes"]
    if not cfg.lanes:
        lines.append("- No lanes configured.")
    for lane in cfg.lanes:
        st = lane_status(cfg, lane, home=resolved_home)
        flags = []
        if not st["folder_exists"]:
            flags.append("**missing folder**")
        else:
            flags.append(f"branch `{st['branch']}`")
            flags.append("clean" if st["dirty_files"] == 0 else f"**{st['dirty_files']} uncommitted**")
            if st["stop_chain"]:
                flags.append("**STOP-CHAIN**")
            if st["gave_up_item"]:
                flags.append(f"**gave-up:{st['gave_up_item']}**")
        lines.append(
            f"- **{lane.name}** ({lane.weight}, {st['agent']}): {st['open_count']} open / {st['done_count']} done; "
            + ", ".join(flags)
        )

    lines += [
        "",
        "## 3. Light Metrics & Model Context Budgets (Last 7 Days)",
        f"- Lane runs: {summary['total_runs']} | Rate-limited: {summary['rate_limited_runs']} | Compacted: {summary['compacted_sessions']}",
        f"- Context fill: median {summary['median_context_pct']}%, max {summary['max_context_pct']}% "
        f"(target: {cfg.metrics.context_target_low*100:.0f}-{cfg.metrics.context_target_high*100:.0f}%, flag: {cfg.metrics.context_flag*100:.0f}%)",
        f"- MCP tool calls: {summary['total_tool_calls']} | Repeated searches: {summary['repeated_searches']}",
        "",
        "### Model Context Window Budgets (for Coordinator lane job sizing)",
        "| Model | Context Window | 20–40% Target Band | Flag Threshold |",
        "|---|---|---|---|",
    ]
    for model_key in sorted(cfg.metrics.model_context_windows):
        win, lo_tok, hi_tok = cfg.metrics.context_budget_tokens(model_key)
        flag_tok = int(round(win * cfg.metrics.context_flag))
        lines.append(
            f"| {model_key} | {win:,} | {lo_tok:,} – {hi_tok:,} | {flag_tok:,} |"
        )
    if summary["models"]:
        lines += [
            "",
            "| Agent | Model | Effort | Runs | Retries | Median min | Median context |",
            "|---|---|---|---|---|---|---|",
        ]
        for m in summary["models"]:
            lines.append(
                f"| {m['agent']} | {m['model']} | {m['effort']} | {m['runs']} | {m['retries']} | {m['median_minutes']} | {m['median_context_pct']}% |"
            )

    lines += ["", "## 4. Workflow Observer Proposals (Last 14 Days)"]
    if not obs["observations"]:
        lines.append("- No bottlenecks or regressions detected.")
    else:
        for item in obs["observations"]:
            lines.append(f"- **[{item['category']}] {item['title']}** — {item['description']} Recommendation: {item['recommendation']}")

    return "\n".join(lines) + "\n"


def run_head_librarian(
    cfg: VanillaConfig,
    *,
    skip_agent: bool = False,
    agent_override: AgentName | None = None,
    home: Path | None = None,
) -> Path:
    """Run the weekly Head Librarian housekeeping pass (written knowledge only, never edits app code)."""
    resolved_home = home or vanilla_home()
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir = reports_dir(resolved_home) / date_str
    rep_dir.mkdir(parents=True, exist_ok=True)

    health_md = "# Health X-Ray\n\nNo project configured.\n"
    if cfg.project and Path(cfg.project.path).is_dir():
        proj_path = Path(cfg.project.path)
        if cfg.tools.keeps_builtin_index:
            db = cfg.librarian_db_path(home=resolved_home)
            if db is not None:
                lib = BuiltinLibrarian(
                    proj_path,
                    db,
                    preset=cfg.behavior_preset(),
                )
                lib.refresh()
        health_md = deterministic_health_check(proj_path)

    health_file = rep_dir / "health.md"
    health_file.write_text(health_md, encoding="utf-8")

    brief_file = rep_dir / "weekly-librarian-brief.md"
    if not skip_agent:
        agent_name = agent_override or cfg.weekly_routine.head_librarian_agent or cfg.user.primary_agent
        backend = get_backend(agent_name)
        prompt = (
            f"{cfg.tools.core_instruction}\n"
            f"You are this week's Head Librarian. Read `{health_file}`.\n"
            "Rules: NEVER edit application code, tests, or requirements. Only report `[report only]` "
            "findings and propose safe written-knowledge fixes.\n"
            f"Write a concise <=60-line plain-language summary to `{brief_file}`."
        )
        backend.run(
            AgentRunRequest(
                prompt=prompt,
                cwd=rep_dir,
                mode=RunMode.READ_ONLY,
                session_name="head-librarian",
                allowed_write_file=brief_file.name,
                log_file=rep_dir / "head-librarian-agent.log",
            )
        )

    if not brief_file.exists():
        brief_file.write_text(
            f"# Weekly Head Librarian Brief — {date_str}\n\n"
            f"Mode: {'dry run (--skip-agent)' if skip_agent else 'fallback (agent produced no file)'}.\n\n"
            + health_md,
            encoding="utf-8",
        )

    # Hardcoded final step: self-audit gaps + immediate fix + structural prevention
    existing_brief = brief_file.read_text(encoding="utf-8")
    if CONCLUSION_HEADING not in existing_brief:
        lib_gaps = detect_librarian_gaps(health_md, repo_configured=bool(cfg.project))
        conclusion = persist_and_render_gaps("librarian", lib_gaps, home=resolved_home, rep_dir=rep_dir)
        brief_file.write_text(existing_brief.rstrip() + "\n" + conclusion, encoding="utf-8")
    else:
        # The agent wrote its own conclusion: there is no data file for it, and an older one from
        # an earlier run today must not be mistaken for it.
        gaps_sidecar_path(rep_dir, "librarian").unlink(missing_ok=True)

    dated_copy = reports_dir(resolved_home) / f"weekly-librarian-brief-{date_str}.md"
    shutil.copyfile(brief_file, dated_copy)
    return dated_copy


def _extract_github_slug(remote: str) -> str:
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)", remote or "")
    return m.group(1) if m else ""


def scan_project_vulnerabilities(cfg: VanillaConfig) -> list[str]:
    """Dependabot-style read-only vulnerability check (GitHub Dependabot alerts + local audit tools)."""
    findings: list[str] = []
    if not cfg.project:
        return ["- No project configured."]

    slug = _extract_github_slug(cfg.project.remote)
    if slug and os.environ.get("VANILLA_SKIP_GH") != "1":
        try:
            proc = subprocess.run(
                [
                    "gh",
                    "api",
                    f"repos/{slug}/dependabot/alerts?state=open&per_page=15",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                import json

                alerts = json.loads(proc.stdout)
                if isinstance(alerts, list) and alerts:
                    for al in alerts[:10]:
                        adv = al.get("security_advisory") or {}
                        dep = (al.get("dependency") or {}).get("package") or {}
                        sev = (adv.get("severity") or "unknown").upper()
                        pkg = dep.get("name") or "?"
                        cve = adv.get("cve_id") or adv.get("ghsa_id") or ""
                        summary = (adv.get("summary") or "")[:100]
                        findings.append(f"- **[{sev}]** `{pkg}` ({cve}): {summary}")
                elif isinstance(alerts, list):
                    findings.append("- GitHub Dependabot: 0 open vulnerability alerts.")
        except Exception:
            pass

    proj_path = Path(cfg.project.path)
    if proj_path.is_dir():
        # Secret & PII Leak Guard (API keys, hardcoded passwords, emails, phones, medical/personal data)
        leak_res = scan_for_secrets_and_pii(proj_path, include_pii_warnings=True, strict=False)
        if leak_res["findings"]:
            findings.append(
                f"- **Secret & PII Leak Guard:** {leak_res['errors']} error(s), {leak_res['warnings']} warning(s) "
                f"across {leak_res['scanned_files']} file(s):"
            )
            for item in leak_res["findings"][:10]:
                sev = item["severity"].upper()
                findings.append(
                    f"  - **[{sev}]** `{item['rule']}` at `{item['path']}:{item['line']}` — {item['message']}"
                )
        else:
            findings.append(
                f"- Secret & PII Leak Guard: clean (0 API keys, passwords, emails, or medical/personal data leaks across {leak_res['scanned_files']} file(s))."
            )

    if proj_path.is_dir() and os.environ.get("VANILLA_SKIP_AUDIT") != "1":
        if (proj_path / "package-lock.json").exists() and shutil.which("npm"):
            try:
                proc = subprocess.run(
                    ["npm", "audit", "--json"],
                    cwd=str(proj_path),
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if proc.stdout.strip():
                    import json

                    data = json.loads(proc.stdout)
                    vulns = (data.get("metadata") or {}).get("vulnerabilities") or {}
                    if vulns:
                        findings.append(
                            f"- npm audit: critical={vulns.get('critical', 0)}, high={vulns.get('high', 0)}, "
                            f"moderate={vulns.get('moderate', 0)}, low={vulns.get('low', 0)}"
                        )
            except Exception:
                pass
        if (proj_path / "pyproject.toml").exists() and shutil.which("pip-audit"):
            try:
                proc = subprocess.run(
                    ["pip-audit", "--format", "json"],
                    cwd=str(proj_path),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if proc.stdout.strip():
                    import json

                    data = json.loads(proc.stdout)
                    deps = data.get("dependencies") if isinstance(data, dict) else data
                    vuln_count = sum(len(d.get("vulns") or []) for d in (deps or []) if isinstance(d, dict))
                    findings.append(f"- pip-audit: {vuln_count} known Python vulnerability finding(s).")
            except Exception:
                pass

    return findings or ["- No local/GitHub audit tool findings (verify via Researcher CVE scan below)."]


def run_weekly_research(
    cfg: VanillaConfig,
    *,
    skip_network: bool = False,
    providers: dict[str, SearchProvider] | None = None,
    home: Path | None = None,
) -> Path:
    """Weekly Researcher pass (runs after Head Librarian, before Coordinator Site Check).

    Covers:
      1. Newly discovered software vulnerabilities (Dependabot-style + CVE research)
      2. Relevant updates to the project's tech stack
      3. Current AI model context windows + exact 20%-40% target token budgets for lane sizing
      4. Up to 3 optional custom watch topics
    """
    resolved_home = home or vanilla_home()
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir = reports_dir(resolved_home) / date_str
    rep_dir.mkdir(parents=True, exist_ok=True)
    r_cfg = cfg.weekly_routine
    stack = list(cfg.project.stack) if cfg.project else []
    stack_label = ", ".join(stack) if stack else "general software"

    lines = [
        f"# Weekly Research Brief — {date_str}",
        "",
        f"Project: `{cfg.project.name if cfg.project else 'unconfigured'}` | Tech stack: `{stack_label}`",
        "",
    ]

    # 1. Vulnerabilities (Dependabot-style)
    vuln_findings: list[str] = []
    if r_cfg.research_check_vulnerabilities:
        lines.append("## 1. Software Vulnerabilities (Dependabot-style)")
        vuln_findings = scan_project_vulnerabilities(cfg)
        lines.extend(vuln_findings)
        if not skip_network:
            cve_topic = f"newly discovered CVE security vulnerabilities {' '.join(stack[:4]) or 'python typescript'}"
            cve_res = run_research(
                cve_topic,
                cfg=cfg,
                domain=ResearchDomain.SOFTWARE,
                goal_context="Dependabot-style weekly security triage",
                max_rounds=2,
                max_results=5,
                providers=providers,
                home=resolved_home,
            )
            kept = cve_res.get("kept_hits") or []
            if kept:
                lines.append("")
                lines.append("Recent vulnerability advisories:")
                for h in kept[:4]:
                    lines.append(f"- **[{h['source']}] [{h['title']}]({h['url']})** — {h['snippet'][:160]}")
        else:
            lines.append("- Network CVE search skipped (`--skip-network`).")
        lines.append("")

    # 2. Tech-stack updates
    if r_cfg.research_check_tech_stack:
        lines.append("## 2. Tech-Stack Updates")
        if skip_network:
            lines.append(f"- Skipped network lookup (`--skip-network`). Tracked stack: `{stack_label}`.")
        else:
            upd_topic = f"latest release breaking changes {' '.join(stack[:4]) or 'python node'}"
            upd_res = run_research(
                upd_topic,
                cfg=cfg,
                domain=ResearchDomain.SOFTWARE,
                goal_context="Keep project dependencies current without surprises",
                max_rounds=2,
                max_results=5,
                providers=providers,
                home=resolved_home,
            )
            kept = upd_res.get("kept_hits") or []
            for h in kept[:4]:
                lines.append(f"- **[{h['source']}] [{h['title']}]({h['url']})** — {h['snippet'][:160]}")
            if not kept:
                lines.append("- No notable stack updates retrieved.")
        lines.append("")

    # 3. AI model context windows (critical for Coordinator 20%-40% lane job sizing!)
    if r_cfg.research_check_context_windows:
        lo_pct = int(round(cfg.metrics.context_target_low * 100))
        hi_pct = int(round(cfg.metrics.context_target_high * 100))
        flag_pct = int(round(cfg.metrics.context_flag * 100))
        lines += [
            f"## 3. AI Model Context Windows & {lo_pct}%–{hi_pct}% Lane Sizing Budgets",
            "",
            "| Model / CLI | Configured Window | Target Job Budget (20–40%) | Flag At |",
            "|---|---|---|---|",
        ]
        # Include configured models + any explicit lane models
        models_to_check = dict(cfg.metrics.model_context_windows)
        for agent in cfg.user.enabled_agents:
            models_to_check.setdefault(agent.value, cfg.metrics.context_window_tokens)
        for lane in cfg.lanes:
            if lane.default_model:
                models_to_check.setdefault(lane.default_model, cfg.metrics.context_window_tokens)

        for mkey, win in sorted(models_to_check.items()):
            lo_tok = int(round(win * cfg.metrics.context_target_low))
            hi_tok = int(round(win * cfg.metrics.context_target_high))
            flag_tok = int(round(win * cfg.metrics.context_flag))
            lines.append(
                f"| `{mkey}` | {win:,} tokens | {lo_tok:,} – {hi_tok:,} tokens | {flag_tok:,} ({flag_pct}%) |"
            )

        if not skip_network:
            ctx_agents = " ".join(a.value for a in cfg.user.enabled_agents) or "claude gemini"
            ctx_res = run_research(
                f"{ctx_agents} official API model context window token limit latest",
                cfg=cfg,
                domain=ResearchDomain.SOFTWARE,
                goal_context=f"Verify exact context windows so Coordinator targets {lo_pct}-{hi_pct}% load per lane job",
                max_rounds=2,
                max_results=5,
                providers=providers,
                home=resolved_home,
            )
            kept = ctx_res.get("kept_hits") or []
            if kept:
                lines.append("")
                lines.append("Latest official context-window references to verify against configured limits:")
                for h in kept[:4]:
                    lines.append(f"- **[{h['source']}] [{h['title']}]({h['url']})** — {h['snippet'][:160]}")
        else:
            lines.append("")
            lines.append("- Network context-window verification skipped (`--skip-network`).")
        lines.append("")

    # 4. Optional custom watch topics (bounded to 3 per weekly run)
    if r_cfg.research_extra_topics:
        lines.append("## 4. Additional Watch Topics")
        for extra in r_cfg.research_extra_topics[:3]:
            lines.append(f"### {extra}")
            if skip_network:
                lines.append("- Skipped (`--skip-network`).")
            else:
                ex_res = run_research(
                    extra,
                    cfg=cfg,
                    domain=ResearchDomain.AUTO,
                    max_rounds=2,
                    max_results=4,
                    providers=providers,
                    home=resolved_home,
                )
                kept = ex_res.get("kept_hits") or []
                for h in kept[:3]:
                    lines.append(f"- **[{h['source']}] [{h['title']}]({h['url']})** — {h['snippet'][:160]}")
                if not kept:
                    lines.append("- No verifiable hits retrieved.")
        lines.append("")

    # Hardcoded final step: self-audit gaps + immediate fix + structural prevention
    res_gaps = detect_researcher_gaps(
        skip_network=skip_network,
        vuln_findings=vuln_findings,
        stack=stack,
        context_checked=r_cfg.research_check_context_windows,
    )
    conclusion = persist_and_render_gaps("researcher", res_gaps, home=resolved_home, rep_dir=rep_dir)

    out_file = rep_dir / "weekly-research.md"
    out_file.write_text("\n".join(lines).rstrip() + "\n" + conclusion, encoding="utf-8")
    dated_copy = reports_dir(resolved_home) / f"weekly-research-brief-{date_str}.md"
    shutil.copyfile(out_file, dated_copy)
    return dated_copy


def run_weekly_accountant(
    cfg: VanillaConfig,
    *,
    skip_gh: bool = False,
    month: str | None = None,
    home: Path | None = None,
) -> Path:
    """Step 3 of the weekly routine (right after Researcher, before CEO & Coordinator).

    Produces a deterministic monthly accounting brief covering subscriptions, weekly
    allowances, GitHub Actions minutes, AI token usage, budget vs spend, month-end estimate,
    and the hardcoded self-audit conclusion.
    """
    resolved_home = home or vanilla_home()
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir = reports_dir(resolved_home) / date_str
    rep_dir.mkdir(parents=True, exist_ok=True)

    summary = build_accounting_summary(cfg, month=month, skip_gh=skip_gh, home=resolved_home)
    md = render_accounting_markdown(summary)

    # Hardcoded final step: self-audit gaps + immediate fix + structural prevention
    acct_gaps = detect_accountant_gaps(summary)
    conclusion = persist_and_render_gaps("accountant", acct_gaps, home=resolved_home, rep_dir=rep_dir)

    out_file = rep_dir / "weekly-accounting.md"
    out_file.write_text(md.rstrip() + "\n" + conclusion, encoding="utf-8")
    dated_copy = reports_dir(resolved_home) / f"weekly-accounting-brief-{date_str}.md"
    shutil.copyfile(out_file, dated_copy)
    return dated_copy


def run_weekly_ceo(
    cfg: VanillaConfig,
    *,
    skip_agent: bool = False,
    agent_override: AgentName | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Step 4 of the weekly routine: CEO reviews all 3 specialist briefs (<=2 retours max),
    drafts long-term root-cause strategy, and writes the Coordinator handover.
    """
    resolved_home = home or vanilla_home()
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir = reports_dir(resolved_home) / date_str
    return run_ceo_review(
        cfg,
        rep_dir,
        skip_agent=skip_agent,
        agent_override=agent_override,
        max_retours=cfg.weekly_routine.ceo_max_retours,
        home=resolved_home,
    )


def run_site_check(
    cfg: VanillaConfig,
    *,
    skip_agent: bool = False,
    agent_override: AgentName | None = None,
    home: Path | None = None,
) -> Path:
    """Run the strictly read-only weekly Coordinator Site Check."""
    resolved_home = home or vanilla_home()
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir = reports_dir(resolved_home) / date_str
    rep_dir.mkdir(parents=True, exist_ok=True)

    facts_md = gather_site_facts(cfg, home=resolved_home)
    facts_file = rep_dir / "site-facts.md"
    facts_file.write_text(facts_md, encoding="utf-8")

    exec_file = rep_dir / "executive-brief.md"
    if not skip_agent:
        agent_name = agent_override or cfg.weekly_routine.site_check_agent or cfg.user.primary_agent
        backend = get_backend(agent_name)
        research_note = (
            f" Also read `{rep_dir / 'weekly-research.md'}` (vulnerabilities, tech-stack updates, and verified 20%-40% model context budgets)."
            if (rep_dir / "weekly-research.md").exists()
            else ""
        )
        acct_note = (
            f" Also read `{rep_dir / 'weekly-accounting.md'}` (monthly budget, current spend, estimated month-end, GitHub Actions minutes, and weekly allowances)."
            if (rep_dir / "weekly-accounting.md").exists()
            else ""
        )
        ceo_note = (
            f" Also read `{rep_dir / 'coordinator-handover.md'}` (the CEO's long-term strategy and priority goals for you to carve into assembly-lane queue items)."
            if (rep_dir / "coordinator-handover.md").exists()
            else ""
        )
        system_note = (
            f" Also read `{rep_dir / 'weekly-system-check.md'}` (measured hardware & software changes on this computer, and settings that no longer match it)."
            if (rep_dir / "weekly-system-check.md").exists()
            else ""
        )
        prompt = (
            f"{cfg.tools.core_instruction}\n"
            f"You are the read-only Director of Operations. Read `{facts_file}`.{system_note}{research_note}{acct_note}{ceo_note}\n"
            "Translate the CEO's handover into concrete assembly-lane queue items sized to "
            f"{int(cfg.metrics.context_target_low*100)}%-{int(cfg.metrics.context_target_high*100)}% of each model's context window, "
            "checking moderate FP & pragmatic DDD compliance.\n"
            "Write a 1-page Executive Brief to `executive-brief.md` with three sections ONLY:\n"
            "  1. Job-Site Vitals (including security alerts, budget/spend status & verified model context windows)\n"
            "  2. Proposed Next-Week Plan (incorporating CEO structural goals)\n"
            "  3. Executive Decisions (3 to 5 yes/no or A/B choices with your recommendation)\n"
            "Do not edit any project files or run destructive commands."
        )
        backend.run(
            AgentRunRequest(
                prompt=prompt,
                cwd=rep_dir,
                mode=RunMode.READ_ONLY,
                session_name="site-check",
                allowed_write_file=exec_file.name,
                log_file=rep_dir / "site-check-agent.log",
            )
        )

    if not exec_file.exists():
        exec_file.write_text(
            f"# Executive Brief — {date_str}\n\n"
            f"Mode: {'facts only (--skip-agent)' if skip_agent else 'fallback (agent produced no file)'}.\n\n"
            + facts_md,
            encoding="utf-8",
        )

    dated_copy = reports_dir(resolved_home) / f"executive-brief-{date_str}.md"
    shutil.copyfile(exec_file, dated_copy)
    return dated_copy


def render_schedule_instructions(cfg: VanillaConfig) -> dict[str, Any]:
    """Generate copy-pasteable cron, systemd, and Windows Task Scheduler definitions."""
    r = cfg.weekly_routine
    cron_days = {
        "sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3,
        "thursday": 4, "friday": 5, "saturday": 6,
    }
    systemd_days = {
        "sunday": "Sun", "monday": "Mon", "tuesday": "Tue", "wednesday": "Wed",
        "thursday": "Thu", "friday": "Fri", "saturday": "Sat",
    }
    ps_days = r.day_of_week.capitalize()
    cmd = "vanilla routine weekly"

    cron_line = f"{r.minute} {r.hour} * * {cron_days[r.day_of_week]} {cmd}"
    systemd_timer = (
        "[Unit]\n"
        "Description=Vanilla Weekly Head Librarian & Site Check\n\n"
        "[Timer]\n"
        f"OnCalendar={systemd_days[r.day_of_week]} *-*-* {r.hour:02d}:{r.minute:02d}:00\n"
        "Persistent=true\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    powershell_cmd = (
        f"$action = New-ScheduledTaskAction -Execute 'vanilla' -Argument 'routine weekly'\n"
        f"$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek {ps_days} -At '{r.hour:02d}:{r.minute:02d}'\n"
        f"Register-ScheduledTask -TaskName 'Vanilla Weekly Routine' -Action $action -Trigger $trigger -Force"
    )
    macos_launchd = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        "  <key>Label</key><string>dev.vanilla.weekly-routine</string>\n"
        "  <key>ProgramArguments</key><array><string>vanilla</string><string>routine</string><string>weekly</string></array>\n"
        f"  <key>StartCalendarInterval</key><dict><key>Weekday</key><integer>{cron_days[r.day_of_week]}</integer>"
        f"<key>Hour</key><integer>{r.hour}</integer><key>Minute</key><integer>{r.minute}</integer></dict>\n"
        "</dict></plist>\n"
    )
    return {
        "enabled": r.enabled,
        "day": r.day_of_week,
        "time": f"{r.hour:02d}:{r.minute:02d}",
        "cron": cron_line,
        "systemd_timer": systemd_timer,
        "macos_launchd_plist": macos_launchd,
        "windows_powershell": powershell_cmd,
    }
