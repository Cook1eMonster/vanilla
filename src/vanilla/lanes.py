"""Dynamic build lanes: queue parser, cross-platform build-chain runner, and lane watcher.

Works with both Claude Code and Gemini CLI across Linux, WSL, macOS, and Windows.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

from vanilla.agents.base import STOP_INSTRUCTION, AgentRunRequest, RunMode
from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, LaneConfig, VanillaConfig, vanilla_home
from vanilla.credentials import agent_git_env
from vanilla.messages import tagged
from vanilla.metrics import metrics_db_path, record_run
from vanilla.resource_monitor import evaluate_throttle, sample_system_resources
from vanilla.safety import (
    LANE_ENV_VAR,
    ensure_lane_push_guard,
    files_changed_since,
    match_gated_paths,
    snapshot_branch_heads,
)
from vanilla.studio import notes_model_for
from vanilla.tools.external_librarian import external_librarian_for
from vanilla.tools.librarian import BuiltinLibrarian

ROUTINE_LIGHT_KINDS = {"check", "doc", "docs", "chore", "test", "tests", "small", "plan"}
_ROUTINE_DESC_PREFIX_RE = re.compile(r"^(?:docs?|chore|test|tests|ci|style)\s*:", re.IGNORECASE)

QUEUE_LINE_RE = re.compile(
    r"^- \[ \] (\S+)\s*\|\s*(build|check)\s*\|\s*([^\s:|]+)(?::([^\s|]+))?\s*\|\s*(.+)$"
)
DONE_LINE_RE = re.compile(r"^- \[[xX]\] ")
ANY_OPEN_RE = re.compile(r"^- \[ \] ")


@dataclass
class QueueItem:
    item_id: str
    kind: str
    model: str
    effort: str
    description: str
    is_hold: bool = False


def resolve_lane_model(
    cfg: VanillaConfig,
    lane: LaneConfig,
    item: QueueItem,
    agent: AgentName,
    *,
    failed_over: bool = False,
) -> str:
    """Choose the model for one lane item.

    Explicit queue or lane overrides always win. When an item leaves the model as `default`,
    routine/check/docs/chore items automatically route to the lighter cloud model (Sonnet /
    Gemini Flash) so heavy reasoning allowances (Opus/Fable) stay reserved for hard builds.
    """
    if failed_over:
        return ""
    if item.model:
        return item.model
    if lane.default_model:
        return lane.default_model
    if item.kind.lower() in ROUTINE_LIGHT_KINDS or _ROUTINE_DESC_PREFIX_RE.match(item.description.strip()):
        return notes_model_for(cfg, agent)
    return ""


def parse_queue(queue_path: Path) -> tuple[list[QueueItem], int, int]:
    """Return (open_items, done_count, malformed_open_count)."""
    if not queue_path.exists():
        return [], 0, 0
    text = queue_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    items: list[QueueItem] = []
    done = 0
    malformed = 0
    for line in text.splitlines():
        if DONE_LINE_RE.match(line):
            done += 1
            continue
        m = QUEUE_LINE_RE.match(line)
        if m:
            item_id = m.group(1)
            model = m.group(3)
            effort = m.group(4) or ""
            items.append(
                QueueItem(
                    item_id=item_id,
                    kind=m.group(2),
                    model="" if model == "default" else model,
                    effort=effort,
                    description=m.group(5).strip(),
                    is_hold=(item_id.upper() == "HOLD"),
                )
            )
        elif ANY_OPEN_RE.match(line):
            if line.strip().upper().startswith("- [ ] HOLD"):
                items.append(
                    QueueItem(
                        item_id="HOLD",
                        kind="check",
                        model="",
                        effort="",
                        description=line.strip(),
                        is_hold=True,
                    )
                )
            else:
                malformed += 1
    return items, done, malformed


def _git(folder: Path, *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(folder), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        return proc.returncode, (proc.stdout or proc.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def logs_dir(home: Path | None = None) -> Path:
    d = (home or vanilla_home()) / "logs" / "lanes"
    d.mkdir(parents=True, exist_ok=True)
    return d


def gave_up_file(lane_name: str, home: Path | None = None) -> Path:
    return logs_dir(home) / f"gave-up-{lane_name}.txt"


def lane_status(cfg: VanillaConfig, lane: LaneConfig, home: Path | None = None) -> dict[str, Any]:
    folder = Path(lane.folder).expanduser()
    exists = folder.is_dir()
    branch = "?"
    dirty_count = 0
    stop_chain = False
    open_items: list[QueueItem] = []
    done_count = 0
    malformed = 0

    if exists:
        rc, out = _git(folder, "rev-parse", "--abbrev-ref", "HEAD")
        if rc == 0:
            branch = out
        rc2, status_out = _git(folder, "status", "--porcelain")
        if rc2 == 0:
            dirty_count = len([ln for ln in status_out.splitlines() if ln.strip()])
        stop_chain = (folder / "STOP-CHAIN").exists()
        open_items, done_count, malformed = parse_queue(folder / lane.queue_file)

    gfile = gave_up_file(lane.name, home)
    gave_up_item = gfile.read_text(encoding="utf-8").strip() if gfile.exists() else ""

    return {
        "name": lane.name,
        "weight": lane.weight,
        "enabled": lane.enabled,
        "agent": cfg.effective_agent(lane.agent).value,
        "folder": str(folder),
        "folder_exists": exists,
        "branch": branch,
        "dirty_files": dirty_count,
        "stop_chain": stop_chain,
        "gave_up_item": gave_up_item,
        "queue_file": lane.queue_file,
        "open_count": len(open_items),
        "done_count": done_count,
        "malformed_lines": malformed,
        "next_item": open_items[0].item_id if open_items else "",
        "next_is_hold": open_items[0].is_hold if open_items else False,
    }


def _interruptible_sleep(seconds: int, stop_file: Path) -> bool:
    """Sleep in 1-second slices (up to `seconds`), returning True early if STOP-CHAIN appears."""
    slept = 0
    while slept < seconds:
        if stop_file.exists():
            return True
        step = min(15, seconds - slept)
        time.sleep(step)
        slept += step
    return stop_file.exists()


def run_lane(
    cfg: VanillaConfig,
    lane_name: str,
    *,
    once: bool = False,
    max_items: int = 30,
    agent_override: AgentName | None = None,
    dry_run: bool = False,
    extra_instruction: str = "",
    home: Path | None = None,
    log_fn: Any = print,
) -> int:
    """Execute the build chain for one lane.

    Exit codes:
      0 — queue finished, `--once`, or `--max` reached cleanly
      2 — human intervention required (STOP-CHAIN, dirty tree, HOLD, CHAIN-STOP, gave-up)
    """
    lane = cfg.get_lane(lane_name)
    if not lane:
        log_fn(f"Lane '{lane_name}' not found.")
        return 2
    if not lane.enabled:
        log_fn(f"Lane '{lane_name}' is disabled.")
        return 2

    folder = Path(lane.folder).expanduser()
    if not folder.is_dir():
        log_fn(f"Lane folder does not exist: {folder}")
        return 2

    resolved_home = home or vanilla_home()
    agent_name = agent_override or cfg.effective_agent(lane.agent)
    active_agent = agent_name
    base_branch = cfg.project.default_branch if cfg.project else "main"
    gfile = gave_up_file(lane.name, resolved_home)
    stop_file = folder / "STOP-CHAIN"

    workers = lane.test_workers or cfg.hardware.recommended_test_workers
    last_item = ""
    attempts = 0
    failed_over_on_item = False
    exit_code = 0

    for _ in range(max_items):
        if stop_file.exists():
            log_fn("STOP-CHAIN is present: stopping. Delete it to resume.")
            exit_code = 2
            break

        # Auto-throttle / Gaming Mode guard: yield CPU/RAM/GPU completely when user is gaming or busy
        effective_workers = workers
        allow_librarian_refresh = True
        low_priority = False
        if cfg.resource_guard.enabled and cfg.resource_guard.auto_throttle:
            while True:
                snap = sample_system_resources(cfg.resource_guard, disk_path=folder, home=resolved_home)
                decision = evaluate_throttle(snap, cfg.resource_guard, base_workers=workers)
                from vanilla.local_runners import apply_recovery_hysteresis

                decision, rec_meta = apply_recovery_hysteresis(snap, decision, cfg, home=resolved_home)
                if rec_meta.get("gas_pedal_applied"):
                    log_fn(f"Auto-throttle GAS PEDAL -> FULL SPEED ({'; '.join(decision.reasons)})")
                if decision.state != "full_speed" and cfg.resource_guard.agentic_autothrottle:
                    from vanilla.local_runners import trigger_agentic_autothrottle
                    from vanilla.resource_monitor import diagnose_system_issues

                    issues = diagnose_system_issues(snap, cfg.resource_guard)
                    decision, _ameta = trigger_agentic_autothrottle(
                        cfg, snap, decision, issues, dry_run=dry_run, home=resolved_home
                    )
                if cfg.local_runners.enabled and cfg.local_runners.throttle_feedback_enabled:
                    from vanilla.local_runners import sync_runners_with_throttle

                    sync_runners_with_throttle(cfg, decision, dry_run=dry_run)
                if decision.state == "standstill":
                    why = "; ".join(decision.reasons)
                    if dry_run:
                        log_fn(f"[dry-run] Auto-throttle STANDSTILL active ({why}) — would wait until PC is free.")
                        return 0
                    log_fn(
                        f"Auto-throttle STANDSTILL ({why}) — pausing lane '{lane.name}' & yielding GPU; "
                        f"checking again in {cfg.resource_guard.cooldown_poll_sec}s."
                    )
                    if _interruptible_sleep(cfg.resource_guard.cooldown_poll_sec, stop_file):
                        log_fn("STOP-CHAIN appeared during auto-throttle pause: stopping.")
                        return 2
                    continue
                effective_workers = decision.recommended_workers
                allow_librarian_refresh = decision.allow_gpu_librarian
                low_priority = decision.low_priority
                if decision.state == "throttled":
                    log_fn(
                        f"Auto-throttle THROTTLED ({'; '.join(decision.reasons)}) — "
                        f"workers={effective_workers}, GPU Librarian yielded."
                    )
                break

        rc, dirty = _git(folder, "status", "--porcelain")
        if rc == 0 and dirty.strip():
            log_fn(f"Uncommitted changes in {folder}: stopping so nothing is lost.")
            exit_code = 2
            break

        if not dry_run and (folder / ".git").exists():
            rc_co, out_co = _git(folder, "checkout", "--quiet", base_branch)
            if rc_co != 0:
                log_fn(f"Failed to checkout '{base_branch}': {out_co}")
                exit_code = 2
                break
            _git(folder, "pull", "--quiet", "--ff-only")

        # Best-effort Librarian refresh before starting the next item (skipped when throttled to yield GPU/CPU)
        if allow_librarian_refresh and cfg.tools.keeps_builtin_index and cfg.project and not dry_run:
            # The GPU Librarian, when in use, re-indexes what the pull changed. Never blocks the lane:
            # a server that is down or does not serve this project simply answers None.
            external = external_librarian_for(cfg)
            if external is not None:
                external.call("refresh_index", {})
            try:
                db = cfg.librarian_db_path(home=resolved_home)
                if db is not None:
                    lib = BuiltinLibrarian(
                        Path(cfg.project.path),
                        db,
                        preset=cfg.behavior_preset(),
                    )
                    lib.refresh()
            except Exception:
                pass

        qpath = folder / lane.queue_file
        items, _done, malformed = parse_queue(qpath)
        if not items:
            if malformed:
                log_fn(f"Malformed unticked line(s) in {qpath}: stopping.")
                exit_code = 2
            else:
                log_fn(f"Lane '{lane.name}': queue is finished.")
            break

        nxt = items[0]
        if nxt.is_hold:
            log_fn(f"Lane '{lane.name}': reached HOLD line — paused cleanly.")
            exit_code = 2
            break

        if gfile.exists() and gfile.read_text(encoding="utf-8").strip() == nxt.item_id:
            log_fn(
                f"Item '{nxt.item_id}' was previously given up on ({gfile}). Delete that file to retry."
            )
            exit_code = 2
            break

        if nxt.item_id == last_item:
            attempts += 1
        else:
            last_item = nxt.item_id
            attempts = 1
            active_agent = agent_name
            failed_over_on_item = False

        if attempts > lane.max_retries:
            log_fn(f"Item '{nxt.item_id}' failed {lane.max_retries} attempts: giving up.")
            gfile.write_text(nxt.item_id + "\n", encoding="utf-8")
            exit_code = 2
            break

        backend = get_backend(active_agent)
        model = resolve_lane_model(cfg, lane, nxt, active_agent, failed_over=failed_over_on_item)
        effort = "" if failed_over_on_item else (nxt.effort or lane.default_effort)
        pr_gate = (
            "Before pushing or opening your PR, you MUST run (1) code simplification on the pending diff "
            "(keeping behavior identical) and (2) a full code review on the pending diff (fixing every validated finding). "
            if cfg.tools.enforce_pr_simplify_and_review
            else ""
        )
        openspec_note = (
            "Follow OpenSpec (`openspec/specs/` and `openspec/changes/`) for any behavior change. "
            if cfg.tools.enforce_openspec
            else ""
        )
        librarian_note = (
            "Load and use Vanilla's Librarian MCP tools (`search_code`, `search_specs`, `search_docs`, "
            "`find_symbol`, `find_callers`, `related_files`) FIRST to locate code, specs, callers, and related tests "
            "instead of running broad `grep`/`rg`/`find` searches in the shell. "
            if cfg.tools.librarian_mode != "disabled"
            else ""
        )
        web_note = (
            "If touching HTML/CSS/client-side JS UI, pull only what you need from the Librarian shelf `search_docs(query=..., shelf='web-guidance')` instead of loading the full 212-page guide. "
            if cfg.tools.modern_web_guidance_enabled
            else ""
        )
        extra_note = f"{extra_instruction.strip()} " if extra_instruction.strip() else ""
        prompt = (
            f"{cfg.tools.core_instruction}\n"
            f"You are running one unattended step in Vanilla build lane '{lane.name}' on branch '{base_branch}'.\n"
            f"Queue file: {lane.queue_file}. Item: {nxt.item_id} ({nxt.kind}). The task is in the <task> block.\n"
            f"{tagged('task', nxt.description)}\n"
            "Do ONLY this item. Never modify another lane's folder or queue. "
            f"{librarian_note}"
            "Run targeted local tests in the foreground (never background-and-poll with `sleep`/`tail`), "
            "and wait for PR checks in one blocking command. "
            "Use the clock and calculator MCP tools for any time or math. "
            f"{openspec_note}{web_note}{pr_gate}{extra_note}"
            "If you are unsure about an external library, API, or fact, use the Researcher (`research_topic`) instead of guessing. "
            f"{STOP_INSTRUCTION}"
        )

        ts_tag = datetime.now(UTC).strftime("%Y%m%d-%H%M")
        log_path = logs_dir(resolved_home) / f"{ts_tag}-{lane.name}-{nxt.item_id}-{attempts}.log"
        log_fn(
            f"== [{lane.name}] {nxt.item_id} ({nxt.kind}) via {active_agent.value} "
            f"{model or 'default'}{(':' + effort) if effort else ''} (attempt {attempts}/{lane.max_retries})"
        )

        req = AgentRunRequest(
            prompt=prompt,
            cwd=folder,
            mode=RunMode.HEADLESS,
            model=model,
            effort=effort,
            session_name=f"chain-{nxt.item_id}",
            env_overrides={
                "PYTEST_WORKERS": str(effective_workers),
                "VANILLA_LOW_PRIORITY": "1" if low_priority else "0",
                # Marks this process as a lane so the pre-push guard applies to it (and only to it).
                LANE_ENV_VAR: lane.name,
                # Scoped agent identity, when the owner has stored one (`vanilla delivery token`).
                **agent_git_env(resolved_home),
            },
            log_file=log_path,
        )

        if dry_run:
            log_fn(f"[dry-run] Would execute: {' '.join(backend.build_command(req))}")
            return 0

        if ensure_lane_push_guard(folder) == "foreign":
            log_fn(
                f"Lane '{lane.name}': a non-Vanilla pre-push hook exists in {folder}, so the lane push guard "
                "was not installed. Gated paths are still checked after each item."
            )
        gated_patterns = list(cfg.project.owner_gated_paths) if cfg.project else []
        heads_before = snapshot_branch_heads(folder)
        _rc_head, head_before = _git(folder, "rev-parse", "HEAD")

        res = backend.run(req)

        gated_touched = match_gated_paths(
            files_changed_since(folder, heads_before, head_before if _rc_head == 0 else ""),
            gated_patterns,
        )
        status = "success" if res.ok else ("stopped" if res.stop_question else "failed")
        if gated_touched:
            status = "stopped"
        if cfg.metrics.enabled:
            record_run(
                lane=lane.name,
                item=nxt.item_id,
                kind=nxt.kind,
                agent=active_agent.value,
                model=model,
                effort=effort,
                duration_sec=res.duration_sec,
                attempts=attempts,
                status=status,
                rate_limited=res.rate_limited,
                stop_reason="gated-path" if gated_touched else (res.stop_question or ""),
                context_window=cfg.metrics.context_window_tokens,
                db_path=metrics_db_path(resolved_home),
            )

        if gated_touched:
            log_fn(
                f"GATED-PATH STOP: item '{nxt.item_id}' changed owner-gated file(s): "
                f"{', '.join(gated_touched)}. These need your approval — review the change, then push it "
                "yourself or undo it. The lane is paused."
            )
            exit_code = 2
            break

        if not res.ok:
            if res.rate_limited and not failed_over_on_item:
                alt = cfg.fallback_for(active_agent, lane)
                if alt and get_backend(alt).find_binary():
                    log_fn(
                        f"Allowance/rate limit hit on '{active_agent.value}' — auto-failing over to '{alt.value}' immediately."
                    )
                    active_agent = alt
                    failed_over_on_item = True
                    continue
            wait_sec = lane.limit_wait_sec if res.rate_limited else lane.retry_wait_sec
            why = "a rate/usage limit" if res.rate_limited else f"exit code {res.returncode}"
            log_fn(f"Session ended with {why}. Waiting {wait_sec}s before retry. Log: {log_path}")
            if _interruptible_sleep(wait_sec, stop_file):
                log_fn("STOP-CHAIN appeared during wait: stopping.")
                exit_code = 2
                break
            continue

        if res.stop_question:
            log_fn(f"CHAIN-STOP: {res.stop_question}")
            exit_code = 2
            break

        if gfile.exists():
            gfile.unlink(missing_ok=True)
        if once:
            break

    return exit_code


def check_lane_alerts(
    cfg: VanillaConfig,
    *,
    min_free_ram_gb: float | None = None,
    home: Path | None = None,
) -> list[str]:
    """Read-only check across all lanes for STOP-CHAIN, gave-up markers, recent CHAIN-STOP logs, and low RAM."""
    resolved_home = home or vanilla_home()
    alerts: list[str] = []

    for lane in cfg.lanes:
        st = lane_status(cfg, lane, home=resolved_home)
        if not st["folder_exists"]:
            alerts.append(f"MISSING  lane {lane.name}: folder {lane.folder} does not exist")
            continue
        if st["stop_chain"]:
            alerts.append(f"STOP-CHAIN  lane {lane.name}: STOP-CHAIN present in {lane.folder}")
        if st["gave_up_item"]:
            alerts.append(f"GAVE-UP  lane {lane.name}: item '{st['gave_up_item']}'")
        if st["next_is_hold"]:
            alerts.append(f"HOLD  lane {lane.name}: paused on HOLD line")

    # Check host free memory
    threshold = min_free_ram_gb if min_free_ram_gb is not None else cfg.metrics.min_free_ram_gb
    if threshold > 0:
        vm = psutil.virtual_memory()
        free_gb = vm.available / (1024**3)
        total_gb = vm.total / (1024**3)
        if free_gb < threshold:
            alerts.append(
                f"MEMORY  {free_gb:.1f} GB available of {total_gb:.1f} GB (under {threshold:.1f} GB threshold)"
            )

    # Best-effort GitHub decision issues check when `gh` is available & repo has remote
    if cfg.project and cfg.project.remote and os.environ.get("VANILLA_SKIP_GH") != "1":
        try:
            proc = subprocess.run(
                [
                    "gh",
                    "issue",
                    "list",
                    "--state",
                    "open",
                    "--search",
                    "Build chain needs your decision in:title",
                    "--json",
                    "number,title",
                ],
                cwd=cfg.project.path if Path(cfg.project.path).is_dir() else None,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                import json

                for issue in json.loads(proc.stdout):
                    alerts.append(f"QUESTION  issue #{issue['number']}: {issue['title']}")
        except Exception:
            pass

    return alerts
