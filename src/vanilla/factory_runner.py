"""Vanilla Factory Runner (`vanilla go`) & Project Blueprint Scope Reconciliation.

Bridges the creative Studio design phase directly into one-command execution:
  Goal -> Functionalities -> Feasibility Reconciliation -> Mockups -> Kanban Roadmap -> `vanilla go`

Modes:
  - Supervised (default, recommended): runs enabled lanes end-to-end and pauses cleanly
    whenever an executive decision is needed (CHAIN-STOP, HOLD, STOP-CHAIN, or retries exhausted).
  - Autopilot (`--autopilot`, opt-in, NOT RECOMMENDED): Coordinator & lanes make sensible
    non-destructive product/engineering decisions aiming for Swiss-clock reliability and a
    clean modern UI by default, notify the owner when finished, and STILL NEVER spend money,
    buy domains, delete stored data, or push silent production deploys without owner approval.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from vanilla.config import VanillaConfig, vanilla_home
from vanilla.lanes import lane_status, run_lane
from vanilla.safety import scan_for_secrets_and_pii
from vanilla.studio import list_coordinator_inbox
from vanilla.tools.clock import clock_now

AUTOPILOT_POSTURE = (
    "AUTOPILOT MODE (explicitly requested by owner): Aim for Swiss-clock reliability "
    "(deterministic tests, clean error handling, moderate FP & pragmatic DDD) and a clean, "
    "modern, accessible UI by default (pull UI guidance from Librarian shelf='web-guidance' when needed). "
    "Make sensible non-destructive engineering and UX choices yourself without stopping on minor preferences. "
    "HARD SAFETY FLOOR (never violate even in Autopilot): NEVER spend money, buy domains, sign up for paid plans, "
    "delete stored user/database data, disable CI/tests, or deploy silently to production — stop and ask with a <chain_stop> block for those."
)


def save_project_blueprint(
    *,
    project_name: str,
    goal: str,
    desired_features: list[str],
    mvp_features: list[str],
    deferred_features: list[str] | None = None,
    mockup_slugs: list[str] | None = None,
    project_slug: str | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Persist the reconciled Goal -> Functionalities -> Reasonable MVP -> Mockups blueprint."""
    resolved_home = home or vanilla_home()
    studio_dir = (
        resolved_home / "projects" / project_slug / "studio"
        if project_slug
        else resolved_home / "studio"
    )
    studio_dir.mkdir(parents=True, exist_ok=True)
    now = clock_now()

    deferred = deferred_features or [f for f in desired_features if f not in mvp_features]
    mockups = mockup_slugs or []
    payload = {
        "project_name": project_name,
        "updated_at": now["local_iso"],
        "goal": goal.strip(),
        "desired_features": desired_features,
        "mvp_features": mvp_features,
        "deferred_features": deferred,
        "mockup_slugs": mockups,
    }

    md_lines = [
        f"# Project Blueprint: {project_name}",
        "",
        f"- **Updated:** {now['local_human']}",
        "",
        "## 1. Main Goal",
        goal.strip(),
        "",
        "## 2. All Desired Functionalities",
        *([f"- {f}" for f in desired_features] or ["- (none listed)"]),
        "",
        "## 3. Feasibility Reconciliation — Reasonable MVP (Build Now)",
        *([f"- [ ] {f}" for f in mvp_features] or ["- (none selected yet)"]),
        "",
        "## 4. Deferred for Later Phases (Not in MVP)",
        *([f"- {f}" for f in deferred] or ["- (none deferred)"]),
        "",
        "## 5. Interactive Mockups",
        *([f"- `{m}` (`~/.vanilla/studio/mockups/{m}/index.html`)" for m in mockups] or ["- Run `vanilla design mockup ... --serve` to create & annotate visual mockups."]),
        "",
        "## 6. Next Step",
        "1. Hand off reconciled MVP specs to Coordinator (`vanilla studio handoff ...`).",
        "2. Inspect Kanban roadmap (`vanilla studio board --serve`).",
        "3. Start building with one command: `vanilla go` (or `vanilla go --autopilot`).",
        "",
    ]
    md_path = studio_dir / "blueprint.md"
    json_path = studio_dir / "blueprint.json"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {**payload, "markdown_path": str(md_path), "json_path": str(json_path)}


def _write_completion_report(
    cfg: VanillaConfig,
    *,
    mode: str,
    lane_results: list[dict[str, Any]],
    pending_inbox: list[dict[str, Any]],
    home: Path,
) -> Path:
    now = clock_now()
    reports_dir = home / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / f"factory-run-{now['date']}.md"

    stopped = [r for r in lane_results if r["exit_code"] != 0]
    status_line = (
        "PAUSED FOR EXECUTIVE DECISION"
        if stopped
        else ("FINISHED — ALL QUEUED LANE WORK COMPLETE" if lane_results else "IDLE — NO QUEUED LANE ITEMS")
    )

    lines = [
        f"# Vanilla Factory Report — {now['date']} ({mode.upper()})",
        "",
        f"- **Finished:** {now['local_human']}",
        f"- **Project:** {cfg.project.name if cfg.project else '(unconfigured)'}",
        f"- **Mode:** `{mode}`",
        f"- **Outcome:** **{status_line}**",
        "",
        "## Lane Results",
    ]
    if lane_results:
        for r in lane_results:
            badge = "DONE" if r["exit_code"] == 0 else "NEEDS DECISION / ATTENTION"
            lines.append(f"- **{r['lane']}** ({r['agent']}): {badge} — exit `{r['exit_code']}` ({r['open_before']} open item(s) at start)")
    else:
        lines.append("- No enabled lanes with open queue items.")

    lines.extend(["", "## Pending Studio OpenSpec Tickets in Coordinator Inbox"])
    if pending_inbox:
        for t in pending_inbox:
            lines.append(f"- `{t['id']}` — {t['title']} ({len(t.get('tasks') or [])} atomic tasks)")
        lines.append("- Tip: Start `vanilla coordinator start` so the Coordinator assigns these OpenSpec tickets onto your lanes.")
    else:
        lines.append("- None waiting.")

    lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def notify_user(message: str, *, silent: bool = False) -> None:
    """Emit a lightweight non-blocking completion chime in the terminal."""
    if silent:
        return
    try:
        sys.stdout.write("\a")
        sys.stdout.flush()
    except Exception:
        pass


def run_factory_go(
    cfg: VanillaConfig,
    *,
    autopilot: bool = False,
    max_items: int = 30,
    dry_run: bool = False,
    notify: bool = True,
    home: Path | None = None,
    log_fn: Any = print,
) -> dict[str, Any]:
    """One-command factory execution (`vanilla go [--autopilot]`).

    Runs all enabled lanes with queued items. Stops cleanly on executive decisions
    in supervised mode, or drives to completion with Swiss-clock + modern-UI posture
    in opt-in autopilot mode, then writes a completion report and notifies the owner.
    """
    resolved_home = home or vanilla_home()
    mode = "autopilot" if autopilot else "supervised"
    extra = AUTOPILOT_POSTURE if autopilot else ""
    pending_inbox = list_coordinator_inbox(status="pending", cfg=cfg, home=resolved_home)

    # Pre-flight secret leak guard: protect beginners/kids from pushing exposed keys or tracked `.env`
    if cfg.project and Path(cfg.project.path).is_dir():
        safety = scan_for_secrets_and_pii(Path(cfg.project.path))
        if not safety["ok"]:
            log_fn(
                f"SAFETY STOP: Found {safety['errors']} exposed secret(s) in {cfg.project.path}. "
                "Fix them before launching build lanes (run `vanilla safety check` for exact lines):"
            )
            for f in safety["findings"]:
                if f["severity"] == "error":
                    log_fn(f"  - [{f['rule']}] {f['path']}:{f['line']} — {f['message']}")
            report_path = _write_completion_report(
                cfg,
                mode=mode,
                lane_results=[],
                pending_inbox=pending_inbox,
                home=resolved_home,
            )
            return {
                "mode": mode,
                "autopilot": autopilot,
                "dry_run": dry_run,
                "lanes_run": [],
                "pending_inbox_count": len(pending_inbox),
                "stopped_for_decision": True,
                "safety_blocked": True,
                "safety_findings": safety["findings"],
                "all_done": False,
                "report_path": str(report_path),
                "exit_code": 2,
            }

    enabled_lanes = [ln for ln in cfg.lanes if ln.enabled]
    lane_results: list[dict[str, Any]] = []
    overall_exit = 0

    if not enabled_lanes:
        log_fn("No enabled build lanes configured. Run `vanilla onboard` or `vanilla lanes add` first.")
    else:
        for ln in enabled_lanes:
            st = lane_status(cfg, ln, home=resolved_home)
            if not st["folder_exists"]:
                log_fn(f"Skipping lane '{ln.name}': folder does not exist ({ln.folder}).")
                lane_results.append(
                    {"lane": ln.name, "agent": st["agent"], "open_before": 0, "exit_code": 2}
                )
                overall_exit = 2
                continue
            if st["open_count"] == 0:
                log_fn(f"Lane '{ln.name}' has no open queue items (already clear).")
                lane_results.append(
                    {"lane": ln.name, "agent": st["agent"], "open_before": 0, "exit_code": 0}
                )
                continue

            log_fn(f"Starting lane '{ln.name}' in {mode} mode ({st['open_count']} queued item(s))...")
            rc = run_lane(
                cfg,
                ln.name,
                max_items=max_items,
                dry_run=dry_run,
                extra_instruction=extra,
                home=resolved_home,
                log_fn=log_fn,
            )
            lane_results.append(
                {
                    "lane": ln.name,
                    "agent": st["agent"],
                    "open_before": st["open_count"],
                    "exit_code": rc,
                }
            )
            if rc != 0:
                overall_exit = rc
                if not autopilot:
                    log_fn(
                        f"Factory paused: lane '{ln.name}' needs your executive decision (see log above)."
                    )
                    break

    report_path = _write_completion_report(
        cfg,
        mode=mode,
        lane_results=lane_results,
        pending_inbox=pending_inbox,
        home=resolved_home,
    )
    if notify and not dry_run:
        notify_user(f"Vanilla factory ({mode}) finished.")

    return {
        "mode": mode,
        "autopilot": autopilot,
        "dry_run": dry_run,
        "lanes_run": lane_results,
        "pending_inbox_count": len(pending_inbox),
        "stopped_for_decision": overall_exit != 0,
        "all_done": overall_exit == 0,
        "report_path": str(report_path),
        "exit_code": overall_exit,
    }
