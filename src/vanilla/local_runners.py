"""Local Docker GitHub Actions Runners — Hardware-Sized & Auto-Throttle Feedback Loop.

Determines optimal runner count and CPU/RAM limits directly from host hardware discovery,
checks Docker availability (triggering Docker installation via `installer.py` when absent),
generates isolated Docker Compose definitions labelled `vanilla.managed=true`, and runs a
closed-loop feedback controller wired to `resource_monitor.py`:

  - `standstill` (user gaming / GPU busy / low RAM / manual pause) -> `docker pause` Vanilla runners (0% CPU/GPU)
  - `throttled`  (elevated CPU)                                    -> `docker update --cpus <half>` on Vanilla runners
  - `full_speed` (PC free)                                         -> `docker unpause` + restore optimal `--cpus`

STRICT CONTAINMENT: Vanilla ONLY inspects and controls containers bearing the exact label
`vanilla.managed=true`. It NEVER touches any other Docker container or host runner.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from vanilla.agents.base import AgentRunRequest, RunMode
from vanilla.agents.registry import get_backend
from vanilla.config import (
    AgentName,
    HardwareProfile,
    LocalRunnersConfig,
    VanillaConfig,
    vanilla_home,
)
from vanilla.resource_monitor import (
    ThrottleDecision,
    diagnose_system_issues,
    evaluate_throttle,
    sample_system_resources,
)
from vanilla.tools.clock import clock_now

VANILLA_RUNNER_LABEL = "vanilla.managed=true"
MIN_RUNNER_RAM_GB = 12.0
MIN_RUNNER_CORES = 4
MIN_RUNNER_DISK_GB = 25.0


@dataclass
class RunnerSizingPlan:
    feasible: bool
    recommended_count: int
    cpus_per_runner: float
    memory_gb_per_runner: float
    docker_installed: bool
    docker_daemon_running: bool
    reason: str


@dataclass
class ManagedRunnerContainer:
    name: str
    status: str  # running | paused | exited | created
    state_raw: str


@dataclass
class DockerStatus:
    installed: bool
    daemon_running: bool
    version: str = ""
    managed_containers: list[ManagedRunnerContainer] = field(default_factory=list)


def compute_optimal_runner_plan(
    hw: HardwareProfile,
    *,
    docker_installed: bool = False,
    docker_daemon_running: bool = False,
) -> RunnerSizingPlan:
    """Compute optimal local Docker GitHub Actions runner count & container limits from hardware specs."""
    if hw.ram_total_gb < MIN_RUNNER_RAM_GB or hw.cpu_physical_cores < MIN_RUNNER_CORES:
        return RunnerSizingPlan(
            feasible=False,
            recommended_count=0,
            cpus_per_runner=0.0,
            memory_gb_per_runner=0.0,
            docker_installed=docker_installed,
            docker_daemon_running=docker_daemon_running,
            reason=(
                f"Host has {hw.ram_total_gb:.1f} GB RAM / {hw.cpu_physical_cores} physical cores "
                f"(needs >= {MIN_RUNNER_RAM_GB:.0f} GB RAM and >= {MIN_RUNNER_CORES} cores for Docker runners). "
                "Keep GitHub-hosted runners so your machine never stutters."
            ),
        )

    if hw.disk_free_gb > 0 and hw.disk_free_gb < MIN_RUNNER_DISK_GB:
        return RunnerSizingPlan(
            feasible=False,
            recommended_count=0,
            cpus_per_runner=0.0,
            memory_gb_per_runner=0.0,
            docker_installed=docker_installed,
            docker_daemon_running=docker_daemon_running,
            reason=(
                f"Only {hw.disk_free_gb:.1f} GB free disk (needs >= {MIN_RUNNER_DISK_GB:.0f} GB for Docker runner images & build caches)."
            ),
        )

    # Reserve 8 GB RAM & 2 physical cores so the user's OS, browser, and AI lanes stay snappy.
    usable_ram = max(4.0, hw.ram_total_gb - 8.0)
    usable_cores = max(2, hw.cpu_physical_cores - 2)

    if hw.ram_total_gb >= 32.0 and hw.cpu_physical_cores >= 12:
        mem_per = 6.0
        cpus_per = 3.0
        max_cap = 4 if hw.ram_total_gb >= 64.0 else 3
    elif hw.ram_total_gb >= 24.0 and hw.cpu_physical_cores >= 8:
        mem_per = 4.0
        cpus_per = 2.5
        max_cap = 3
    else:
        mem_per = 4.0
        cpus_per = 2.0
        max_cap = 2

    by_ram = max(1, int(usable_ram // mem_per))
    by_cpu = max(1, int(usable_cores // cpus_per))
    count = max(1, min(max_cap, by_ram, by_cpu))

    return RunnerSizingPlan(
        feasible=True,
        recommended_count=count,
        cpus_per_runner=cpus_per,
        memory_gb_per_runner=mem_per,
        docker_installed=docker_installed,
        docker_daemon_running=docker_daemon_running,
        reason=(
            f"Host ({hw.cpu_physical_cores}C, {hw.ram_total_gb:.0f} GB RAM, {hw.disk_free_gb:.0f} GB free disk) "
            f"cleanly supports {count} local Docker runner(s) at {cpus_per:.1f} CPUs / {mem_per:.0f} GB RAM each, "
            "leaving 8+ GB RAM & 2+ cores reserved and auto-pausing whenever you game."
        ),
    )


def inspect_docker_status(
    *,
    runner_fn: Callable[[list[str]], tuple[int, str]] | None = None,
) -> DockerStatus:
    """Check whether Docker CLI & daemon are available and list ONLY `vanilla.managed=true` runner containers."""
    if os.environ.get("VANILLA_SKIP_DOCKER") == "1" and runner_fn is None:
        return DockerStatus(installed=bool(shutil.which("docker")), daemon_running=False)

    if runner_fn is None and not shutil.which("docker"):
        return DockerStatus(installed=False, daemon_running=False)

    def _run(cmd: list[str]) -> tuple[int, str]:
        if runner_fn is not None:
            return runner_fn(cmd)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            return proc.returncode, (proc.stdout or proc.stderr or "").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    rc, ver = _run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if rc != 0:
        return DockerStatus(installed=True, daemon_running=False)

    rc_ps, out_ps = _run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"label={VANILLA_RUNNER_LABEL}",
            "--format",
            "{{.Names}}\t{{.State}}\t{{.Status}}",
        ]
    )
    containers: list[ManagedRunnerContainer] = []
    if rc_ps == 0 and out_ps:
        for line in out_ps.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                name = parts[0].strip()
                state_raw = parts[1].strip().lower()
                status_txt = parts[2].strip().lower() if len(parts) > 2 else state_raw
                norm = "paused" if "paused" in status_txt or state_raw == "paused" else state_raw
                containers.append(
                    ManagedRunnerContainer(name=name, status=norm, state_raw=status_txt)
                )
    return DockerStatus(
        installed=True,
        daemon_running=True,
        version=ver,
        managed_containers=containers,
    )


def render_runners_compose_yaml(cfg: VanillaConfig) -> str:
    """Generate a clean, isolated Docker Compose stack for Vanilla's local GitHub Actions runners."""
    rcfg = cfg.local_runners
    count = max(1, rcfg.runner_count)
    labels_csv = ",".join(rcfg.labels or ["self-hosted", "vanilla-local"])
    repo_url = cfg.project.remote if (cfg.project and cfg.project.remote) else "${GITHUB_REPO_URL}"

    services: dict[str, Any] = {}
    for idx in range(1, count + 1):
        cname = f"{rcfg.container_prefix}-{idx}"
        services[cname] = {
            "image": rcfg.docker_image,
            "container_name": cname,
            "restart": "unless-stopped",
            "cpus": rcfg.cpus_per_runner,
            "mem_limit": f"{int(round(rcfg.memory_gb_per_runner * 1024))}m",
            "labels": {
                "vanilla.managed": "true",
                "vanilla.role": "github-runner",
                "vanilla.runner_index": str(idx),
            },
            "environment": {
                "REPO_URL": repo_url,
                "ACCESS_TOKEN": "${GITHUB_RUNNER_TOKEN}",
                "RUNNER_NAME": cname,
                "RUNNER_WORKDIR": "/tmp/runner",
                "LABELS": labels_csv,
                "EPHEMERAL": "true" if rcfg.ephemeral else "false",
            },
            "volumes": [
                "/var/run/docker.sock:/var/run/docker.sock",
            ],
        }

    doc = {
        "name": "vanilla-local-runners",
        "services": services,
    }
    header = (
        "# Generated by Vanilla — Hardware-Sized Local GitHub Actions Runners\n"
        "# Export GITHUB_RUNNER_TOKEN (never commit secrets!) and start with:\n"
        "#   docker compose -f docker-compose.yml up -d\n"
        "# Managed automatically by Vanilla Auto-Throttle (`vanilla runners watch` / `vanilla top`).\n\n"
    )
    return header + yaml.safe_dump(doc, sort_keys=False)


def write_runners_compose(cfg: VanillaConfig, *, home: Path | None = None) -> Path:
    """Write `~/.vanilla/generated/runners/docker-compose.yml`."""
    out = (home or vanilla_home()) / "generated" / "runners" / "docker-compose.yml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_runners_compose_yaml(cfg), encoding="utf-8")
    return out


def sync_runners_with_throttle(
    cfg: VanillaConfig,
    decision: ThrottleDecision,
    *,
    dry_run: bool = False,
    runner_fn: Callable[[list[str]], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Closed-loop feedback step: disable, throttle, or re-enable ONLY `vanilla.managed=true`
    Docker runner containers to match the Resource Monitor's live `ThrottleDecision`:

      - `standstill` (gaming / GPU busy / low RAM / manual pause):
          * `disable_on_standstill=True` (default): `docker stop` frees 100% of RAM, CPU & GPU!
          * `disable_on_standstill=False`: `docker pause` freezes CPU at 0%.
      - `throttled` (elevated CPU):
          * If >1 runner is active, disables excess runners (`docker stop`) leaving 1 active,
            and halves `--cpus` on the remaining runner.
      - `full_speed` (PC comfortably free):
          * Re-enables disabled/stopped (`docker start`) and paused (`docker unpause`) Vanilla
            runners and restores optimal `--cpus`.
    """
    status = inspect_docker_status(runner_fn=runner_fn)
    if not status.installed or not status.daemon_running:
        return {
            "state": decision.state,
            "docker_ready": False,
            "containers_seen": 0,
            "actions": [],
            "note": "Docker daemon not running or not installed; no container actions needed.",
        }

    def _exec(cmd: list[str]) -> tuple[int, str]:
        if dry_run:
            return 0, f"[dry-run] {' '.join(cmd)}"
        if runner_fn is not None:
            return runner_fn(cmd)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            return proc.returncode, (proc.stdout or proc.stderr or "").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    full_cpus = max(0.5, float(cfg.local_runners.cpus_per_runner))
    throttled_cpus = max(0.5, round(full_cpus / 2.0, 2))
    disable_mode = cfg.local_runners.disable_on_standstill
    actions: list[dict[str, Any]] = []

    running_containers = [c for c in status.managed_containers if c.status == "running"]

    for c in status.managed_containers:
        if decision.state == "standstill":
            if disable_mode and c.status in ("running", "paused"):
                cmd = ["docker", "stop", c.name]
                rc, out = _exec(cmd)
                actions.append(
                    {"container": c.name, "action": "disable_stop", "command": cmd, "ok": rc == 0, "output": out}
                )
            elif not disable_mode and c.status == "running":
                cmd = ["docker", "pause", c.name]
                rc, out = _exec(cmd)
                actions.append(
                    {"container": c.name, "action": "pause", "command": cmd, "ok": rc == 0, "output": out}
                )
        elif decision.state == "throttled":
            if c.status == "running":
                # Keep at most 1 runner alive under load (disable extras to reclaim RAM/CPU)
                if len(running_containers) > 1 and c is not running_containers[0]:
                    cmd = ["docker", "stop", c.name]
                    rc, out = _exec(cmd)
                    actions.append(
                        {"container": c.name, "action": "disable_excess", "command": cmd, "ok": rc == 0, "output": out}
                    )
                else:
                    cmd = ["docker", "update", "--cpus", f"{throttled_cpus:g}", c.name]
                    rc, out = _exec(cmd)
                    actions.append(
                        {
                            "container": c.name,
                            "action": "throttle_cpus",
                            "cpus": throttled_cpus,
                            "command": cmd,
                            "ok": rc == 0,
                            "output": out,
                        }
                    )
        else:  # full_speed -> re-enable disabled/stopped and paused runners + restore full CPUs
            if c.status in ("exited", "created", "stopped"):
                cmd_st = ["docker", "start", c.name]
                rc_s, out_s = _exec(cmd_st)
                actions.append(
                    {"container": c.name, "action": "reenable_start", "command": cmd_st, "ok": rc_s == 0, "output": out_s}
                )
            elif c.status == "paused":
                cmd_unp = ["docker", "unpause", c.name]
                rc_u, out_u = _exec(cmd_unp)
                actions.append(
                    {"container": c.name, "action": "unpause", "command": cmd_unp, "ok": rc_u == 0, "output": out_u}
                )
            if c.status in ("running", "paused", "exited", "created", "stopped"):
                cmd_rst = ["docker", "update", "--cpus", f"{full_cpus:g}", c.name]
                rc_r, out_r = _exec(cmd_rst)
                actions.append(
                    {
                        "container": c.name,
                        "action": "restore_cpus",
                        "cpus": full_cpus,
                        "command": cmd_rst,
                        "ok": rc_r == 0,
                        "output": out_r,
                    }
                )

    return {
        "state": decision.state,
        "docker_ready": True,
        "containers_seen": len(status.managed_containers),
        "actions": actions,
        "reasons": decision.reasons,
    }


def cheap_model_for(cfg: VanillaConfig, agent: AgentName) -> str:
    """Return the configured ultra-cheap model for hourly triage (Haiku for Claude, Flash-Lite for Gemini)."""
    defaults = {"claude": "claude-haiku-4-5", "gemini": "gemini-2.5-flash-lite"}
    return cfg.local_runners.hourly_cheap_models.get(agent.value) or defaults[agent.value]


def run_hourly_resource_check(
    cfg: VanillaConfig,
    *,
    skip_agent: bool = False,
    force_ai: bool = False,
    dry_run: bool = False,
    agent_override: AgentName | None = None,
    home: Path | None = None,
    runner_fn: Callable[[list[str]], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Run the once-per-hour Resource Monitor + Docker Runner disable/re-enable check.

    Token economy:
      - Deterministic Python measures resources, disables/re-enables runners, and flags diagnostics (0 tokens).
      - Calls a cheap fast model (Claude Haiku or Gemini Flash-Lite) ONLY when a diagnostic issue or
        runner state change occurred (or when `force_ai=True`), keeping token spend near zero on quiet hours.
    """
    resolved_home = home or vanilla_home()
    anchor = Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else Path.cwd()
    now = clock_now()

    snap = sample_system_resources(cfg.resource_guard, disk_path=anchor, home=resolved_home)
    decision = evaluate_throttle(
        snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers
    )
    issues = diagnose_system_issues(snap, cfg.resource_guard)
    sync_res = sync_runners_with_throttle(cfg, decision, dry_run=dry_run, runner_fn=runner_fn)

    agent = agent_override or cfg.user.primary_agent
    cheap_model = cheap_model_for(cfg, agent)
    ai_note = ""
    ai_invoked = False

    should_call_ai = (not skip_agent) and (force_ai or bool(issues) or bool(sync_res["actions"]))
    if should_call_ai and not dry_run:
        backend = get_backend(agent)
        if backend.find_binary():
            summary_facts = (
                f"Time: {now['local_human']}\n"
                f"Throttle state: {decision.state} ({'; '.join(decision.reasons)})\n"
                f"CPU: {snap.cpu_pct}% | RAM free: {snap.ram_available_gb}/{snap.ram_total_gb} GB | Disk free: {snap.disk_free_gb} GB\n"
                f"Runner actions: {len(sync_res['actions'])}\n"
                f"Issues: {[f'{i.severity}:{i.title} - {i.detail}' for i in issues]}\n"
            )
            prompt = (
                f"{cfg.tools.core_instruction}\n"
                "You are Vanilla's hourly PC health & runner triage assistant (cheap fast model).\n"
                "Read the exact telemetry below and output at most 5 concise plain-English bullet lines: "
                "what changed, whether any process/thermal issue needs the user's attention, and one clear next step.\n\n"
                + summary_facts
            )
            res = backend.run(
                AgentRunRequest(
                    prompt=prompt,
                    cwd=resolved_home,
                    mode=RunMode.READ_ONLY,
                    model=cheap_model,
                    session_name="hourly-resource-check",
                )
            )
            ai_invoked = True
            ai_note = (res.stdout or "").strip()[:1200]

    reports_dir = resolved_home / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / "hourly-resources-latest.md"
    lines = [
        f"# Hourly Resource & Runner Check — {now['local_human']}",
        "",
        f"- **Auto-Throttle State:** `{decision.state.upper()}` ({'; '.join(decision.reasons)})",
        f"- **Host:** CPU {snap.cpu_pct:.1f}% | RAM {snap.ram_available_gb:.1f}/{snap.ram_total_gb:.1f} GB free | Disk {snap.disk_free_gb:.1f} GB free",
        f"- **Managed Runners:** {sync_res['containers_seen']} seen | {len(sync_res['actions'])} action(s)",
        f"- **Cheap Triage Model:** `{agent.value}/{cheap_model}` (invoked={ai_invoked})",
        "",
        "## Runner Actions",
        *(
            [f"- `{a['container']}` -> `{a['action']}` (ok={a['ok']})" for a in sync_res["actions"]]
            or ["- None needed."]
        ),
        "",
        "## Flagged PC Diagnostics",
        *(
            [f"- **[{i.severity.upper()}] {i.title}:** {i.detail} ({i.suggestion})" for i in issues]
            or ["- Clean: no issues detected."]
        ),
    ]
    if ai_note:
        lines += ["", f"## Triage Summary ({cheap_model})", ai_note]
    lines.append("")
    report_path.write_text("\n".join(lines), encoding="utf-8")

    return {
        "checked_at": now["local_iso"],
        "state": decision.state,
        "cheap_model": f"{agent.value}/{cheap_model}",
        "ai_invoked": ai_invoked,
        "actions": sync_res["actions"],
        "diagnostics_count": len(issues),
        "report_path": str(report_path),
    }


def render_hourly_runner_schedule(cfg: VanillaConfig) -> dict[str, Any]:
    """Generate once-per-hour OS schedule commands (cron, systemd timer, Windows Task Scheduler)."""
    mins = max(5, min(1440, cfg.local_runners.hourly_check_interval_min))
    cron_expr = "0 * * * *" if mins == 60 else (f"*/{mins} * * * *" if mins < 60 else f"0 */{max(1, mins // 60)} * * *")
    cmd = "vanilla runners hourly"
    return {
        "interval_min": mins,
        "cheap_models": cfg.local_runners.hourly_cheap_models,
        "cron": f"{cron_expr} {cmd}",
        "systemd_timer": (
            "[Unit]\nDescription=Vanilla Hourly Resource & Local Runner Auto-Throttle Check\n\n"
            "[Timer]\n"
            + ("OnCalendar=hourly\n" if mins == 60 else f"OnUnitActiveSec={mins}m\n")
            + "Persistent=true\n\n[Install]\nWantedBy=timers.target\n"
        ),
        "windows_powershell": (
            f'$action = New-ScheduledTaskAction -Execute "vanilla" -Argument "runners hourly"\n'
            f'$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {mins})\n'
            'Register-ScheduledTask -TaskName "Vanilla-Hourly-Runners" -Action $action -Trigger $trigger -Force'
        ),
    }


def run_runner_feedback_loop(
    cfg: VanillaConfig,
    *,
    once: bool = False,
    every_sec: int = 15,
    dry_run: bool = False,
    home: Path | None = None,
    log_fn: Any = print,
    runner_fn: Callable[[list[str]], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Run the live Resource Monitor <-> Local Docker Runners auto-throttle feedback loop."""
    resolved_home = home or vanilla_home()
    anchor = Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else Path.cwd()
    last_result: dict[str, Any] = {}
    while True:
        snap = sample_system_resources(cfg.resource_guard, disk_path=anchor, home=resolved_home)
        decision = evaluate_throttle(
            snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers
        )
        res = sync_runners_with_throttle(cfg, decision, dry_run=dry_run, runner_fn=runner_fn)
        last_result = res
        if res["actions"]:
            log_fn(
                f"[runners-feedback] state={decision.state.upper()} -> "
                f"{len(res['actions'])} container action(s) ({'; '.join(decision.reasons)})"
            )
        elif once:
            log_fn(
                f"[runners-feedback] state={decision.state.upper()} | "
                f"managed_containers={res['containers_seen']} | docker_ready={res['docker_ready']}"
            )
        if once:
            break
        time.sleep(max(3, every_sec))
    return last_result


def local_runners_config_from_plan(
    plan: RunnerSizingPlan, *, enabled: bool
) -> LocalRunnersConfig:
    return LocalRunnersConfig(
        enabled=enabled and plan.feasible,
        runner_count=plan.recommended_count if (enabled and plan.feasible) else 0,
        cpus_per_runner=plan.cpus_per_runner or 2.0,
        memory_gb_per_runner=plan.memory_gb_per_runner or 4.0,
    )


def sizing_plan_to_dict(plan: RunnerSizingPlan) -> dict[str, Any]:
    return asdict(plan)
