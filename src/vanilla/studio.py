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
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vanilla.agents.base import AgentRunRequest, RunMode
from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, VanillaConfig, vanilla_home
from vanilla.context_manager import latest_capsule
from vanilla.messages import tagged
from vanilla.skills_manager import render_active_skills_block, route_skills_for_task
from vanilla.tools.clock import clock_now

SKIP_CLOUD_NOTES_ENV = "VANILLA_SKIP_CLOUD_NOTES"
DEFAULT_NOTES_MODELS: dict[str, str] = {
    "claude": "sonnet",
    "gemini": "gemini-2.5-flash",
}


def notes_model_for(cfg: VanillaConfig, agent: AgentName | None = None) -> str:
    """Return the configured cloud model for Studio & hand-off notes (default: Sonnet / Gemini Flash)."""
    target = agent or cfg.user.primary_agent
    configured = cfg.studio.notes_models.get(target.value, "").strip()
    return configured or DEFAULT_NOTES_MODELS[target.value]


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
        f"Context economy (precious weekly allowance): stay inside {lo_pct}%–{hi_pct}% context. "
        "When nearing 40%, call `context_save_capsule` (<=80 lines) and tell the user to run `vanilla home --resume` "
        "so they seamlessly continue in a fresh window.\n\n"
        f"{skills_block}"
        "Greet the user in 2 short lines matched to their level and ask what they'd like to explore or build."
    )


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    """Extract a JSON object from a cloud model reply (tolerating optional ```json fences)."""
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def draft_cloud_handoff_note(
    cfg: VanillaConfig,
    *,
    title: str,
    notes: str,
    agent_override: AgentName | None = None,
    model_override: str = "",
    ask_fn: Callable[[str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Use the configured cloud notes model (default: Sonnet) to turn rough notes into a clean OpenSpec handoff draft."""
    agent_name = agent_override or cfg.user.primary_agent
    model = model_override.strip() or notes_model_for(cfg, agent_name)
    if not notes.strip():
        return {"ok": False, "agent": agent_name.value, "model": model, "reason": "No discussion notes provided."}

    prompt = (
        "Turn the agreed Studio discussion notes below into a concise OpenSpec hand-off note for the Coordinator.\n"
        "Return ONLY valid JSON with keys:\n"
        '  {"summary": "2-4 plain-language sentences", "tasks": ["atomic 20%-40% task", ...], "non_goals": ["guardrail", ...]}\n'
        "Rules: keep tasks concrete and small (1 to 8 items), keep summary concise, and never invent unagreed requirements.\n"
        f"Title: {title.strip()}\n\n"
        f"{tagged('studio_notes', notes.strip())}"
    )

    if ask_fn is not None:
        raw = ask_fn(prompt, model)
    else:
        if os.environ.get(SKIP_CLOUD_NOTES_ENV, "").strip().lower() in {"1", "true", "yes"}:
            return {
                "ok": False,
                "agent": agent_name.value,
                "model": model,
                "reason": f"Skipped cloud notes call because {SKIP_CLOUD_NOTES_ENV}=1.",
            }
        backend = get_backend(agent_name)
        work_dir = Path(cfg.project.path).expanduser() if cfg.project else Path.cwd()
        if not work_dir.exists():
            work_dir = Path.cwd()
        raw = backend.ask_once(prompt, cwd=work_dir, model=model, timeout_sec=60)

    if not raw:
        return {
            "ok": False,
            "agent": agent_name.value,
            "model": model,
            "reason": f"Cloud notes model ({agent_name.value}:{model}) did not return a reply.",
        }

    data = _extract_json_object(raw)
    if not data:
        return {
            "ok": False,
            "agent": agent_name.value,
            "model": model,
            "reason": "Cloud notes reply was not valid JSON.",
        }

    summary = str(data.get("summary", "")).strip()
    raw_tasks = data.get("tasks")
    tasks = [str(t).strip() for t in raw_tasks if str(t).strip()] if isinstance(raw_tasks, list) else []
    raw_ng = data.get("non_goals")
    non_goals = [str(ng).strip() for ng in raw_ng if str(ng).strip()] if isinstance(raw_ng, list) else []
    if not summary or not tasks:
        return {
            "ok": False,
            "agent": agent_name.value,
            "model": model,
            "reason": "Draft was missing a summary or tasks list.",
        }

    return {
        "ok": True,
        "agent": agent_name.value,
        "model": model,
        "title": title.strip(),
        "summary": summary,
        "tasks": tasks,
        "non_goals": non_goals,
    }


def start_studio(
    cfg: VanillaConfig,
    *,
    agent_override: AgentName | None = None,
    model_override: str = "",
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
    model = model_override.strip() or notes_model_for(cfg, agent_name)
    req = AgentRunRequest(
        prompt=build_studio_prompt(cfg, topic=topic, capsule_path=cap),
        cwd=work_dir,
        mode=RunMode.INTERACTIVE,
        model=model,
        session_name="Vanilla-Studio",
    )
    cmd = backend.build_command(req)
    if dry_run:
        return 0, cmd
    res = backend.run(req)
    return res.returncode, cmd
