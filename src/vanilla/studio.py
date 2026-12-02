"""Studio ("Home Page") & Background Coordinator OpenSpec Inbox.

Separates creative exploration from lane execution so the Coordinator NEVER suffers context rot:
  - `vanilla home` / `vanilla studio`: The user's clean interactive Home Page terminal where
    ideas are explored freely with the Researcher, Product Designer, and always-loaded
    `software-engineer` skill, with automatic 20%–40% context rotation via handoff capsules.
  - When an idea is agreed, Studio compiles it into clean OpenSpec (`proposal.md` + atomic
    `tasks.md`) and drops a structured ticket into `~/.vanilla/coordinator-inbox/`.
  - The background Coordinator (`vanilla coordinator inbox` / `start --background`) reads ONLY
    structured OpenSpec handoffs and lane alerts — zero brainstorming clutter in its context!
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vanilla.agents.base import AgentRunRequest, RunMode
from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, VanillaConfig, vanilla_home
from vanilla.context_manager import latest_capsule
from vanilla.local_writer import clear_studio_session, new_session_id, record_studio_session
from vanilla.skills_manager import render_active_skills_block, route_skills_for_task
from vanilla.tools.clock import clock_now


def inbox_dir(home: Path | None = None, *, project_slug: str | None = None) -> Path:
    base = home or vanilla_home()
    d = (base / "projects" / project_slug / "coordinator-inbox") if project_slug else (base / "coordinator-inbox")
    d.mkdir(parents=True, exist_ok=True)
    return d


def render_openspec_proposal(
    *,
    slug: str,
    title: str,
    summary: str,
    tasks: list[str],
    non_goals: list[str] | None = None,
) -> tuple[str, str]:
    """Generate clean OpenSpec `proposal.md` and atomic `tasks.md` (sized for 20%–40% lanes)."""
    now = clock_now()
    proposal_lines = [
        f"# OpenSpec Proposal: {title}",
        "",
        f"- **Change ID:** `{slug}`",
        f"- **Created:** {now['local_human']}",
        "- **Status:** proposed (handed off from Vanilla Studio to Coordinator)",
        "",
        "## Why & Goal",
        summary.strip(),
        "",
        "## Non-Goals / Guardrails",
        *([f"- {ng.strip()}" for ng in (non_goals or []) if ng.strip()] or ["- Keep diffs focused; moderate FP & pragmatic DDD."]),
        "",
    ]

    task_lines = [
        f"# Tasks: {title} (`{slug}`)",
        "",
        "Each task below is carved to fit comfortably within **20%–40%** of the active model's context window.",
        "",
    ]
    for idx, t in enumerate(tasks, start=1):
        task_lines.append(f"- [ ] {idx}.1 {t.strip()}")
    if not tasks:
        task_lines.append("- [ ] 1.1 Implement core requirement with tests")
    task_lines.append("")

    return "\n".join(proposal_lines), "\n".join(task_lines)


def create_openspec_handoff(
    cfg: VanillaConfig,
    *,
    slug: str,
    title: str,
    summary: str,
    tasks: list[str],
    non_goals: list[str] | None = None,
    write_to_repo: bool = False,
    written_by: str = "agent",
    home: Path | None = None,
) -> dict[str, Any]:
    """Compile an agreed Studio idea into OpenSpec files and drop a ticket into Coordinator's inbox."""
    resolved_home = home or vanilla_home()
    clean_slug = re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-") or "change"
    proposal_md, tasks_md = render_openspec_proposal(
        slug=clean_slug,
        title=title,
        summary=summary,
        tasks=tasks,
        non_goals=non_goals,
    )

    # Save OpenSpec artifacts under per-project inbox staging (and optionally straight into repo's openspec/changes/)
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    ibx = inbox_dir(resolved_home, project_slug=cfg.project_slug())
    ticket_id = f"{ts}-{clean_slug}"
    attempt = 2
    while (ibx / f"{ticket_id}.json").exists():  # same name twice in one second: never overwrite a ticket
        ticket_id = f"{ts}-{clean_slug}-{attempt}"
        attempt += 1
    spec_dir = ibx / ticket_id
    spec_dir.mkdir(parents=True, exist_ok=True)
    prop_file = spec_dir / "proposal.md"
    tasks_file = spec_dir / "tasks.md"
    prop_file.write_text(proposal_md, encoding="utf-8")
    tasks_file.write_text(tasks_md, encoding="utf-8")

    repo_spec_dir = ""
    if write_to_repo and cfg.project and Path(cfg.project.path).is_dir():
        target = Path(cfg.project.path) / "openspec" / "changes" / clean_slug
        target.mkdir(parents=True, exist_ok=True)
        (target / "proposal.md").write_text(proposal_md, encoding="utf-8")
        (target / "tasks.md").write_text(tasks_md, encoding="utf-8")
        repo_spec_dir = str(target)

    ticket = {
        "id": ticket_id,
        "created_at": clock_now()["local_iso"],
        "slug": clean_slug,
        "title": title,
        "summary": summary,
        "tasks": tasks,
        "non_goals": non_goals or [],
        "status": "pending",  # pending | queued | done | dismissed
        "written_by": written_by,  # "agent", or "local:<model>" when the local writer drafted it
        "proposal_path": str(prop_file),
        "tasks_path": str(tasks_file),
        "repo_openspec_dir": repo_spec_dir,
    }
    ticket_file = ibx / f"{ticket_id}.json"
    ticket_file.write_text(json.dumps(ticket, indent=2) + "\n", encoding="utf-8")
    return ticket


def list_coordinator_inbox(
    *,
    status: str | None = None,
    project_slug: str | None = None,
    cfg: VanillaConfig | None = None,
    home: Path | None = None,
) -> list[dict[str, Any]]:
    slug = project_slug or (cfg.project_slug() if cfg else None)
    resolved_home = home or vanilla_home()
    if slug:
        dirs = [inbox_dir(resolved_home, project_slug=slug)]
    else:
        dirs = [inbox_dir(resolved_home)]
        proj_root = resolved_home / "projects"
        if proj_root.is_dir():
            dirs.extend(sorted(proj_root.glob("*/coordinator-inbox")))

    tickets: list[dict[str, Any]] = []
    for ibx in dirs:
        for p in sorted(ibx.glob("*.json"), reverse=True):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if status and data.get("status") != status:
                continue
            tickets.append(data)
    return tickets


def update_inbox_ticket(
    ticket_id: str,
    status: str,
    *,
    project_slug: str | None = None,
    cfg: VanillaConfig | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    allowed = {"pending", "queued", "done", "dismissed"}
    if status not in allowed:
        raise ValueError(f"Invalid status '{status}'. Allowed: {', '.join(sorted(allowed))}")
    slug = project_slug or (cfg.project_slug() if cfg else None)
    resolved_home = home or vanilla_home()
    p = inbox_dir(resolved_home, project_slug=slug) / f"{ticket_id}.json"
    if not p.exists() and not slug:
        matches = list((resolved_home / "projects").glob(f"*/coordinator-inbox/{ticket_id}.json"))
        if matches:
            p = matches[0]
    if not p.exists():
        raise KeyError(f"Coordinator inbox ticket '{ticket_id}' not found.")
    data = json.loads(p.read_text(encoding="utf-8"))
    data["status"] = status
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def build_studio_prompt(
    cfg: VanillaConfig,
    *,
    topic: str = "",
    capsule_path: Path | None = None,
    local_writer: bool = False,
) -> str:
    """Build the clean, token-economical launch prompt for Vanilla's Home Page Studio."""
    project_name = cfg.project.name if cfg.project else "your project"
    level = cfg.user.experience_level.value
    skills = route_skills_for_task(topic or "idea design openspec research")
    skills_block = render_active_skills_block(skills)
    lo_pct = int(round(cfg.metrics.context_target_low * 100))
    hi_pct = int(round(cfg.metrics.context_target_high * 100))

    capsule_note = (
        f"Resume seamlessly from your handoff capsule at `{capsule_path}` (do not re-read old transcripts).\n"
        if capsule_path
        else ""
    )
    topic_note = f"Initial topic from user: {topic}\n" if topic else ""
    writer_note = (
        "Hand-off notes on this computer are drafted by a local model, to save your allowance: when an idea is agreed, "
        "do NOT write the summary and tasks yourself. Call `studio_draft_handoff(slug, title, focus)`; it reads this "
        "conversation and returns a draft. Show the draft to the user, check it against what was agreed, and when the "
        "user says yes call `studio_handoff_to_coordinator(slug, title, draft_id=...)`, passing `summary`, `tasks` or "
        "`non_goals` only for a part that needs correcting. If the draft tool answers that it cannot, tell the user in "
        "one line and write the note yourself.\n"
        if local_writer
        else ""
    )

    return (
        f"{cfg.tools.core_instruction}\n"
        f"You are Vanilla Studio — the user's Home Page workspace for '{project_name}' (user level: `{level}`).\n"
        f"{capsule_note}{topic_note}"
        "Your job is to guide the user through the full creative-to-build flow cleanly:\n"
        "  1. Clarify the main Goal and desired Functionalities, then reconcile what is reasonable for MVP (`studio_save_blueprint`).\n"
        "  2. For UI design ideas, call `design_inspiration(topic)` (strictly <=3 curated sites: Dribbble + up to 2 picks).\n"
        "  3. For visual mockups or numbered image-sequence animations (`01.png`, `02.png`, `03.png`... + motion description), "
        "call `design_create_mockup` so the user gets an interactive Figma-style browser canvas (`vanilla design mockup ... --serve`). "
        "Visual design is a human reflection process — NEVER rush the user; wait until they save feedback, then call `design_read_feedback`.\n"
        "  4. Research open questions with `research_topic`, compile agreed specs into OpenSpec (`studio_handoff_to_coordinator`), "
        "and show the Kanban roadmap (`studio_kanban_board`). From there, one command (`vanilla go`) starts the build factory.\n"
        "NEVER clutter the Coordinator's context with brainstorming and NEVER edit build-queue files directly.\n"
        f"{writer_note}"
        f"Context economy (precious weekly allowance): stay inside {lo_pct}%–{hi_pct}% context. "
        "When nearing 40%, call `context_save_capsule` (<=80 lines) and tell the user to run `vanilla home --resume` "
        "so they seamlessly continue in a fresh window.\n\n"
        f"{skills_block}"
        "Greet the user in 2 short lines matched to their level and ask what they'd like to explore or build."
    )


def start_studio(
    cfg: VanillaConfig,
    *,
    agent_override: AgentName | None = None,
    topic: str = "",
    resume: bool = False,
    dry_run: bool = False,
    home: Path | None = None,
) -> tuple[int, list[str]]:
    """Launch Vanilla Studio (the user's Home Page terminal) with fresh context or latest capsule."""
    agent_name = agent_override or cfg.user.primary_agent
    backend = get_backend(agent_name)
    work_dir = Path(cfg.project.path).expanduser() if cfg.project else Path.cwd()
    if not work_dir.exists():
        work_dir = Path.cwd()

    cap = latest_capsule("studio", home=home) if resume else None
    # The local note writer reads this window's saved chat, which only Claude Code lets us find
    # (by choosing the session's id). Off, or with another agent, the launch is unchanged.
    local_writer = cfg.studio_writer.enabled and agent_name == AgentName.CLAUDE
    session_id = new_session_id() if local_writer else ""
    req = AgentRunRequest(
        prompt=build_studio_prompt(cfg, topic=topic, capsule_path=cap, local_writer=local_writer),
        cwd=work_dir,
        mode=RunMode.INTERACTIVE,
        session_name="Vanilla-Studio",
        session_id=session_id,
    )
    cmd = backend.build_command(req)
    if dry_run:
        return 0, cmd
    if local_writer:
        record_studio_session(
            session_id=session_id, agent=agent_name.value, cwd=work_dir, capsule_path=cap, home=home
        )
    else:
        clear_studio_session(home)
    res = backend.run(req)
    return res.returncode, cmd
