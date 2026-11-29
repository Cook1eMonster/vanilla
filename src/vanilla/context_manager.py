"""Context Window Auto-Manager & Seamless Fresh-Window Session Rotator.

Keeps every interactive session (Studio Home Page and Coordinator) inside the 20%–40%
context sweet spot so weekly allowance tokens aren't wasted on bloated context or context rot:

  - < 20%       : `fresh`       (plenty of room)
  - 20% – 40%   : `sweet_spot`  (optimal working zone)
  - 40% – 45%   : `rotate_soon` (finish current thought, prepare handoff capsule)
  - >= 45% or compacted : `rotate_now` (auto-save <=80-line capsule & open a fresh window)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vanilla.config import VanillaConfig, vanilla_home
from vanilla.metrics import scan_claude_project_sessions
from vanilla.tools.clock import clock_now

MAX_CAPSULE_LINES = 80


@dataclass
class ContextStatus:
    model_key: str
    tokens_used: int
    window_tokens: int
    pct: float
    target_low_pct: float
    target_high_pct: float
    flag_pct: float
    compacted: bool
    zone: str  # fresh | sweet_spot | rotate_soon | rotate_now
    should_rotate: bool
    recommendation: str


def evaluate_context_load(
    cfg: VanillaConfig,
    tokens_used: int,
    *,
    model_key: str | None = None,
    compacted: bool = False,
) -> ContextStatus:
    """Classify current token load against the active model's 20%–40% sweet spot."""
    key = model_key or cfg.user.primary_agent.value
    window, _lo_tok, _hi_tok = cfg.metrics.context_budget_tokens(key)
    ratio = (tokens_used / window) if window > 0 else 0.0
    pct = round(ratio * 100.0, 1)
    lo = round(cfg.metrics.context_target_low * 100.0, 1)
    hi = round(cfg.metrics.context_target_high * 100.0, 1)
    flag = round(cfg.metrics.context_flag * 100.0, 1)

    if compacted or pct >= flag:
        zone = "rotate_now"
        should_rotate = True
        rec = (
            f"Context at {pct}% (flag {flag}%{', compacted' if compacted else ''}). "
            "Save a <=80-line handoff capsule and auto-switch to a fresh window immediately."
        )
    elif pct >= hi:
        zone = "rotate_soon"
        should_rotate = True
        rec = (
            f"Context reached {pct}% (top of {lo:.0f}%–{hi:.0f}% sweet spot). "
            "Finish this exchange, save a handoff capsule, and rotate to a fresh window."
        )
    elif pct >= lo:
        zone = "sweet_spot"
        should_rotate = False
        rec = f"Context at {pct}% — right inside the {lo:.0f}%–{hi:.0f}% sweet spot."
    else:
        zone = "fresh"
        should_rotate = False
        rec = f"Context at {pct}% — fresh window with plenty of headroom."

    return ContextStatus(
        model_key=key,
        tokens_used=tokens_used,
        window_tokens=window,
        pct=pct,
        target_low_pct=lo,
        target_high_pct=hi,
        flag_pct=flag,
        compacted=compacted,
        zone=zone,
        should_rotate=should_rotate,
        recommendation=rec,
    )


def handoffs_dir(home: Path | None = None) -> Path:
    d = (home or vanilla_home()) / "handoffs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_handoff_capsule(
    *,
    role: str,
    goal: str,
    decisions: list[str],
    next_step: str,
    active_skills: list[str] | None = None,
    files_touched: list[str] | None = None,
    open_questions: list[str] | None = None,
    home: Path | None = None,
) -> Path:
    """Persist a compact <=80-line clock-stamped capsule so a fresh window resumes seamlessly."""
    now = clock_now()
    skills_str = ", ".join(active_skills or ["software-engineer"])
    lines = [
        f"# Session Handoff Capsule ({role})",
        f"- **Saved:** {now['local_human']}",
        f"- **Active skills:** {skills_str}",
        "",
        "## Goal",
        f"- {goal.strip()}",
        "",
        "## Decisions Made",
        *([f"- {d.strip()}" for d in decisions[:12]] or ["- (none yet)"]),
        "",
        "## Exact Next Step",
        f"- {next_step.strip()}",
    ]
    if files_touched:
        lines += ["", "## Files Touched", *[f"- `{f}`" for f in files_touched[:12]]]
    if open_questions:
        lines += ["", "## Open Questions", *[f"- {q.strip()}" for q in open_questions[:6]]]

    if len(lines) > MAX_CAPSULE_LINES:
        lines = lines[: MAX_CAPSULE_LINES - 1] + ["- ...(trimmed to stay <=80 lines)"]

    ts_slug = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = handoffs_dir(home)
    capsule_path = out_dir / f"capsule-{role}-{ts_slug}.md"
    latest_path = out_dir / f"latest-{role}.md"
    content = "\n".join(lines) + "\n"
    capsule_path.write_text(content, encoding="utf-8")
    latest_path.write_text(content, encoding="utf-8")
    return capsule_path


def latest_capsule(role: str, *, home: Path | None = None) -> Path | None:
    p = handoffs_dir(home) / f"latest-{role}.md"
    return p if p.exists() else None


def check_live_folder_context(
    cfg: VanillaConfig,
    folder: Path | str,
    *,
    model_key: str | None = None,
) -> dict[str, Any]:
    """Inspect the latest local Claude Code session for `folder` and check if rotation is due."""
    sessions = scan_claude_project_sessions(
        folder, sessions_base=cfg.metrics.claude_sessions_dir, days=2
    )
    if not sessions:
        status = evaluate_context_load(cfg, 0, model_key=model_key, compacted=False)
        return {"measured": False, **asdict(status)}
    latest = sessions[0]
    status = evaluate_context_load(
        cfg,
        int(latest.get("context_peak") or 0),
        model_key=model_key,
        compacted=bool(latest.get("compacted")),
    )
    return {
        "measured": True,
        "session_title": latest.get("title", ""),
        "requests": latest.get("requests", 0),
        **asdict(status),
    }
