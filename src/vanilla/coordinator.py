"""Interactive Coordinator launcher and <=100-line clock-stamped state manager."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from vanilla.agents.base import AgentRunRequest, RunMode
from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, VanillaConfig
from vanilla.tools.clock import clock_now

MAX_STATE_LINES = 100


def coordinator_prompt(cfg: VanillaConfig, state_rel_path: str) -> str:
    project_name = cfg.project.name if cfg.project else "this project"
    lanes_str = ", ".join(ln.name for ln in cfg.lanes) or "none configured"
    lo_pct = int(round(cfg.metrics.context_target_low * 100))
    hi_pct = int(round(cfg.metrics.context_target_high * 100))
    return (
        f"{cfg.tools.core_instruction}\n"
        f"You are the background Coordinator for '{project_name}'.\n"
        f"Read `{state_rel_path}` first, then check `coordinator_inbox` for structured OpenSpec handoffs from Vanilla Studio.\n"
        f"Configured lanes: {lanes_str}. Carve OpenSpec handoffs into atomic lane items targeting {lo_pct}%–{hi_pct}% context.\n"
        "Stay strictly operational (brainstorming belongs in `vanilla home` / Studio, never here) to prevent context rot.\n"
        "Use Vanilla MCP tools (`clock_now`, `calculate`, `search_code`, `related_files`, `metrics_summary`, "
        "`workflow_observe`, `coordinator_inbox`, `context_save_capsule`) — never guess numbers or time.\n"
        "Report where things stand in at most 3 concise lines and wait for the owner.\n"
        "When your context nears 40%, or when the owner says 'checkpoint & hand off', rewrite the state file "
        f"({MAX_STATE_LINES} lines max), run `vanilla coordinator save-state`, and reply: "
        "'State saved. Ready to rotate to a fresh Coordinator session.'"
    )


def start_coordinator(
    cfg: VanillaConfig,
    *,
    agent_override: AgentName | None = None,
    remote_control: bool = False,
    dry_run: bool = False,
) -> tuple[int, list[str]]:
    agent_name = agent_override or cfg.user.primary_agent
    backend = get_backend(agent_name)

    coord_dir = Path(
        (cfg.project.coordinator_folder if cfg.project and cfg.project.coordinator_folder else "")
        or (cfg.project.path if cfg.project else Path.cwd())
    ).expanduser()
    if not coord_dir.exists():
        coord_dir = Path(cfg.project.path).expanduser() if cfg.project else Path.cwd()

    state_rel = ".coordinator-state/coordinator-state.md"
    state_file = coord_dir / state_rel
    if not state_file.exists():
        state_file.parent.mkdir(parents=True, exist_ok=True)
        now = clock_now()
        state_file.write_text(
            f"# Coordinator State\n\nLast saved: {now['local_human']}\n\n"
            "## Priorities\n- (none yet)\n\n## Active Lanes\n- (none)\n\n"
            "## Decisions Waiting\n- (none)\n",
            encoding="utf-8",
        )

    req = AgentRunRequest(
        prompt=coordinator_prompt(cfg, state_rel),
        cwd=coord_dir,
        mode=RunMode.INTERACTIVE,
        session_name="Coordinator",
        remote_control=remote_control,
    )
    cmd = backend.build_command(req)
    if dry_run:
        return 0, cmd
    res = backend.run(req)
    return res.returncode, cmd


def save_coordinator_state(
    state_file: Path,
    *,
    max_lines: int = MAX_STATE_LINES,
    commit: bool = False,
) -> dict[str, Any]:
    """Enforce the <=100-line cap, stamp exact host clock time, and optionally commit."""
    if not state_file.exists():
        raise FileNotFoundError(f"Coordinator state file not found: {state_file}")

    lines = state_file.read_text(encoding="utf-8").splitlines()
    if len(lines) > max_lines:
        raise ValueError(
            f"State file has {len(lines)} lines (limit is {max_lines}). Compact resolved items to archive first."
        )

    now = clock_now()
    stamp = f"Last saved: {now['local_human']}"
    updated = False
    for idx, line in enumerate(lines):
        if line.startswith("Last saved:"):
            lines[idx] = stamp
            updated = True
            break
    if not updated:
        lines.insert(1 if lines and lines[0].startswith("#") else 0, stamp)

    state_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    committed = False
    if commit and (state_file.parent / ".git").exists():
        subprocess.run(["git", "-C", str(state_file.parent), "add", state_file.name], check=False)
        proc = subprocess.run(
            ["git", "-C", str(state_file.parent), "commit", "-m", f"checkpoint: {now['date']} {now['time']}"],
            capture_output=True,
            text=True,
            check=False,
        )
        committed = proc.returncode == 0

    return {
        "path": str(state_file),
        "lines": len(lines),
        "stamped": stamp,
        "committed": committed,
    }
