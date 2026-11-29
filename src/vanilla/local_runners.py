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

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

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
    DiagnosticIssue,
    ResourceSnapshot,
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
        }
        if rcfg.allow_docker_in_jobs:
            # Opt-in only: this hands every CI job control of Docker on the host.
            services[cname]["volumes"] = ["/var/run/docker.sock:/var/run/docker.sock"]

    doc = {
        "name": "vanilla-local-runners",
        "services": services,
    }
    header = (
        "# Generated by Vanilla — Hardware-Sized Local GitHub Actions Runners\n"
        "# Export GITHUB_RUNNER_TOKEN (never commit secrets!) and start with:\n"
        "#   docker compose -f docker-compose.yml up -d\n"
        "# Managed automatically by Vanilla Auto-Throttle (`vanilla runners watch` / `vanilla top`).\n"
    )
    if not is_image_pinned(rcfg.docker_image):
        header += (
            f"# WARNING: `{rcfg.docker_image}` is a moving tag, so the code that runs your CI can change\n"
            "# without notice. Run `vanilla runners pin` to lock it to an exact image digest.\n"
        )
    if rcfg.allow_docker_in_jobs:
        header += (
            "# WARNING: `allow_docker_in_jobs` is on, so CI jobs can control Docker on this computer.\n"
            "# Keep it on only if your checks really need to build images or start service containers.\n"
        )
    else:
        header += (
            "# CI jobs are boxed in: they cannot reach Docker on this computer. If a check needs to build\n"
            "# images or use `services:`, set `local_runners.allow_docker_in_jobs: true` in config.yaml.\n"
        )
    return header + "\n" + yaml.safe_dump(doc, sort_keys=False)


def is_image_pinned(image: str) -> bool:
    """True when a Docker image reference names an exact digest instead of a moving tag."""
    return "@sha256:" in (image or "")


def resolve_image_digest(
    image: str,
    *,
    pull: bool = False,
    runner_fn: Callable[[list[str]], tuple[int, str]] | None = None,
) -> str | None:
    """Resolve a tagged image to `repo@sha256:...` using the local Docker daemon.

    Reads the digest of the copy already on this machine; `pull=True` fetches the tag first.
    Returns None when Docker is unavailable or the image has not been pulled yet.
    """
    if is_image_pinned(image):
        return image
    if runner_fn is None and (os.environ.get("VANILLA_SKIP_DOCKER") == "1" or not shutil.which("docker")):
        return None

    def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
        if runner_fn is not None:
            return runner_fn(cmd)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return proc.returncode, (proc.stdout or proc.stderr or "").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    if pull:
        rc_pull, _ = _run(["docker", "pull", image], 900)
        if rc_pull != 0:
            return None
    rc, out = _run(
        ["docker", "image", "inspect", "--format", "{{range .RepoDigests}}{{println .}}{{end}}", image],
        15,
    )
    if rc != 0:
        return None
    repo = image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
    digests = [ln.strip() for ln in out.splitlines() if "@sha256:" in ln]
    for ref in digests:
        if ref.split("@", 1)[0].endswith(repo):
            return ref
    return digests[0] if digests else None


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
    """Return the configured ultra-cheap model for resource triage (Haiku for Claude, Flash-Lite for Gemini)."""
    defaults = {"claude": "claude-haiku-4-5", "gemini": "gemini-2.5-flash-lite"}
    return cfg.local_runners.hourly_cheap_models.get(agent.value) or defaults[agent.value]


ALLOWED_AGENTIC_ACTIONS = {"full_speed", "throttle_half", "disable_runners", "standstill_all"}


def _agentic_cooldown_file(home: Path) -> Path:
    d = home / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "agentic-throttle-last.json"


def _throttle_state_file(home: Path) -> Path:
    d = home / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "throttle-state.json"


def _is_immediate_brake_condition(snap: ResourceSnapshot, cfg: VanillaConfig) -> bool:
    """Conditions that bypass the 30s sustained-load debounce and brake immediately (0s delay)."""
    if snap.manual_pause_active:
        return True
    if cfg.resource_guard.pause_on_game_detected and snap.detected_foreground_apps:
        return True
    effective_ram_floor = (
        min(cfg.resource_guard.min_free_ram_gb, round(max(1.0, snap.ram_total_gb * 0.15), 1))
        if snap.ram_total_gb > 0
        else cfg.resource_guard.min_free_ram_gb
    )
    if snap.ram_available_gb < effective_ram_floor:
        return True
    return any(
        g.temperature_c is not None and g.temperature_c >= cfg.resource_guard.gpu_temp_warn_c
        for g in snap.gpus
    )


def apply_recovery_hysteresis(
    snap: ResourceSnapshot,
    raw_decision: ThrottleDecision,
    cfg: VanillaConfig,
    *,
    home: Path | None = None,
    now_epoch: float | None = None,
) -> tuple[ThrottleDecision, dict[str, Any]]:
    """Symmetric Swiss-clock hysteresis: debounced braking on brief spikes + smooth gas-pedal recovery.

    - **Immediate brakes (`0s`):** manual Gaming Mode pause, known game detected, GPU overheating,
      or critical low RAM.
    - **Sustained-load brakes (`brake_sustained_sec`, default `30s`):** brief CPU/GPU/VRAM spikes
      are ignored so opening a browser or short compile bursts never prematurely stop runners or
      spend agentic tokens; only sustained load (`>= 30s`) trips the brakes.
    - **Gas pedal recovery (`recovery_stable_sec`, default `90s`):** confirms resources stay free
      before ramping back up to `full_speed` (re-enables runners, full CPUs, GPU Librarian & resets
      the agentic cooldown).
    """
    resolved_home = home or vanilla_home()
    sfile = _throttle_state_file(resolved_home)
    now_ts = now_epoch if now_epoch is not None else time.time()
    prev: dict[str, Any] = {}
    if sfile.exists():
        try:
            prev = json.loads(sfile.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            prev = {}

    prev_state = str(prev.get("state") or "full_speed")
    brake_needed = max(0, int(cfg.resource_guard.brake_sustained_sec))
    stable_needed = max(0, int(cfg.resource_guard.recovery_stable_sec))

    # Case 1: High load / gaming / thermal / low RAM
    if raw_decision.state != "full_speed":
        # Immediate brake if already throttled/paused OR if it's an unambiguous emergency/game
        if prev_state != "full_speed" or brake_needed == 0 or _is_immediate_brake_condition(snap, cfg):
            sfile.write_text(
                json.dumps(
                    {"state": raw_decision.state, "busy_since": None, "free_since": None, "updated_epoch": now_ts},
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            return raw_decision, {
                "transition": f"{prev_state}->{raw_decision.state}",
                "gas_pedal_applied": False,
                "waiting_brake_sec": 0,
                "waiting_recovery_sec": 0,
            }

        # Pure CPU/GPU/VRAM spike while at full_speed -> require sustained load for `brake_sustained_sec` (30s)
        busy_since = prev.get("busy_since")
        if busy_since is None:
            busy_since = now_ts
        elapsed_busy = max(0.0, now_ts - float(busy_since))

        if elapsed_busy < brake_needed:
            remaining_b = int(round(brake_needed - elapsed_busy))
            sfile.write_text(
                json.dumps(
                    {"state": "full_speed", "busy_since": busy_since, "free_since": None, "updated_epoch": now_ts},
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            stay_full = ThrottleDecision(
                state="full_speed",
                recommended_workers=max(1, cfg.hardware.recommended_test_workers),
                allow_gpu_librarian=True,
                low_priority=False,
                reasons=[
                    f"Brief CPU/GPU spike detected — ignoring unless sustained for {remaining_b}s more (prevents false braking)."
                ],
            )
            return stay_full, {
                "transition": "spike_debouncing",
                "gas_pedal_applied": False,
                "waiting_brake_sec": remaining_b,
                "waiting_recovery_sec": 0,
            }

        # Sustained >= 30s -> TRIP THE BRAKES!
        sfile.write_text(
            json.dumps(
                {"state": raw_decision.state, "busy_since": None, "free_since": None, "updated_epoch": now_ts},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        sustained_decision = ThrottleDecision(
            state=raw_decision.state,
            recommended_workers=raw_decision.recommended_workers,
            allow_gpu_librarian=raw_decision.allow_gpu_librarian,
            low_priority=raw_decision.low_priority,
            reasons=[
                f"Sustained high utilization ({int(elapsed_busy)}s >= {brake_needed}s) — braking: "
                + "; ".join(raw_decision.reasons)
            ],
        )
        return sustained_decision, {
            "transition": f"{prev_state}->{raw_decision.state}",
            "gas_pedal_applied": False,
            "waiting_brake_sec": 0,
            "waiting_recovery_sec": 0,
        }

    # Case 2: PC is free now, and was ALREADY at full_speed -> clear any brief spike timer & stay full speed
    if prev_state == "full_speed":
        sfile.write_text(
            json.dumps(
                {"state": "full_speed", "busy_since": None, "free_since": None, "updated_epoch": now_ts},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return raw_decision, {
            "transition": "steady_full_speed",
            "gas_pedal_applied": False,
            "waiting_brake_sec": 0,
            "waiting_recovery_sec": 0,
        }

    # Case 3: Recovering from `standstill` or `throttled` -> check recovery hysteresis window
    free_since = prev.get("free_since")
    if free_since is None:
        free_since = now_ts
    elapsed_free = max(0.0, now_ts - float(free_since))

    if elapsed_free < stable_needed:
        remaining = int(round(stable_needed - elapsed_free))
        sfile.write_text(
            json.dumps(
                {"state": prev_state, "busy_since": None, "free_since": free_since, "updated_epoch": now_ts},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        held = ThrottleDecision(
            state=prev_state,  # type: ignore[arg-type]
            recommended_workers=0 if prev_state == "standstill" else max(1, cfg.hardware.recommended_test_workers // 2),
            allow_gpu_librarian=False,
            low_priority=True,
            reasons=[
                f"Resources clearing — confirming stability for {remaining}s before pushing gas pedal back to FULL SPEED (prevents loading-screen flap)."
            ],
        )
        return held, {
            "transition": "recovery_confirming",
            "gas_pedal_applied": False,
            "waiting_brake_sec": 0,
            "waiting_recovery_sec": remaining,
        }

    # Stability window passed -> PUSH THE GAS PEDAL BACK TO FULL SPEED!
    sfile.write_text(
        json.dumps(
            {"state": "full_speed", "busy_since": None, "free_since": None, "updated_epoch": now_ts},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _agentic_cooldown_file(resolved_home).unlink(missing_ok=True)
    gas_decision = ThrottleDecision(
        state="full_speed",
        recommended_workers=max(1, cfg.hardware.recommended_test_workers),
        allow_gpu_librarian=True,
        low_priority=False,
        reasons=[
            f"Resources free & stable ({int(elapsed_free)}s) — pushing gas pedal back to FULL SPEED (re-enabling all runners, full CPUs & GPU Librarian)."
        ],
    )
    return gas_decision, {
        "transition": f"{prev_state}->full_speed",
        "gas_pedal_applied": True,
        "waiting_brake_sec": 0,
        "waiting_recovery_sec": 0,
    }


def is_high_resource_trigger(
    snap: ResourceSnapshot,
    decision: ThrottleDecision,
    issues: list[DiagnosticIssue],
) -> bool:
    """Zero-token deterministic tripwire: returns True ONLY when host utilization is high or an issue is flagged."""
    if decision.state != "full_speed":
        return True
    return any(i.severity in ("critical", "warning") for i in issues)


def _cooldown_allows_agentic(home: Path, cooldown_min: int, *, force: bool = False) -> bool:
    if force:
        return True
    cfile = _agentic_cooldown_file(home)
    if not cfile.exists():
        return True
    try:
        data = json.loads(cfile.read_text(encoding="utf-8"))
        last_ts = float(data.get("epoch", 0.0))
        return (time.time() - last_ts) >= max(60.0, cooldown_min * 60.0)
    except (ValueError, OSError):
        return True


def _record_agentic_invocation(home: Path, payload: dict[str, Any]) -> None:
    cfile = _agentic_cooldown_file(home)
    cfile.write_text(
        json.dumps({"epoch": time.time(), "at": clock_now()["local_iso"], **payload}, indent=2) + "\n",
        encoding="utf-8",
    )


def parse_agentic_throttle_response(raw_text: str) -> dict[str, str] | None:
    """Extract and strictly validate the cheap model's JSON action response."""
    if not raw_text:
        return None
    m = re.search(r"\{[\s\S]*?\}", raw_text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    action = str(data.get("action") or "").strip().lower()
    if action not in ALLOWED_AGENTIC_ACTIONS:
        return None
    return {
        "action": action,
        "reason": str(data.get("reason") or "").strip()[:240],
        "suspected_cause": str(data.get("suspected_cause") or "").strip()[:160],
        "user_alert": str(data.get("user_alert") or "").strip()[:240],
    }


def apply_agentic_decision_with_safety_floor(
    base_decision: ThrottleDecision,
    snap: ResourceSnapshot,
    cfg: VanillaConfig,
    agentic: dict[str, str],
) -> ThrottleDecision:
    """Apply the cheap model's nuanced decision while enforcing hard non-negotiable safety floors.

    The model can NEVER override thermal protection (>= gpu_temp_warn_c), critical low RAM,
    or manual Gaming Mode pause back to `full_speed`.
    """
    effective_ram_floor = (
        min(cfg.resource_guard.min_free_ram_gb, round(max(1.0, snap.ram_total_gb * 0.15), 1))
        if snap.ram_total_gb > 0
        else cfg.resource_guard.min_free_ram_gb
    )
    hard_standstill = (
        snap.manual_pause_active
        or snap.ram_available_gb < effective_ram_floor
        or any(
            g.temperature_c is not None and g.temperature_c >= cfg.resource_guard.gpu_temp_warn_c
            for g in snap.gpus
        )
    )
    action = agentic["action"]
    reason = f"Agentic auto-throttle ({action}): {agentic['reason'] or agentic['suspected_cause'] or 'high load'}"

    if hard_standstill:
        return ThrottleDecision(
            state="standstill",
            recommended_workers=0,
            allow_gpu_librarian=False,
            low_priority=True,
            reasons=[*base_decision.reasons, f"{reason} (hard safety floor enforced)"],
        )

    if action in ("disable_runners", "standstill_all"):
        return ThrottleDecision(
            state="standstill",
            recommended_workers=0 if action == "standstill_all" else max(1, base_decision.recommended_workers),
            allow_gpu_librarian=False,
            low_priority=True,
            reasons=[reason],
        )
    if action == "throttle_half":
        base_w = max(1, cfg.hardware.recommended_test_workers // 2)
        return ThrottleDecision(
            state="throttled",
            recommended_workers=base_w,
            allow_gpu_librarian=False,
            low_priority=True,
            reasons=[reason],
        )
    # action == "full_speed" (model judged the spike to be a brief benign burst, no hard floor tripped)
    return ThrottleDecision(
        state="full_speed",
        recommended_workers=max(1, cfg.hardware.recommended_test_workers),
        allow_gpu_librarian=True,
        low_priority=False,
        reasons=[reason],
    )


def trigger_agentic_autothrottle(
    cfg: VanillaConfig,
    snap: ResourceSnapshot,
    base_decision: ThrottleDecision,
    issues: list[DiagnosticIssue],
    *,
    force_ai: bool = False,
    skip_agent: bool = False,
    dry_run: bool = False,
    agent_override: AgentName | None = None,
    home: Path | None = None,
    ai_caller: Callable[[str, str, AgentName], str] | None = None,
) -> tuple[ThrottleDecision, dict[str, Any]]:
    """Event-driven cheap-model auto-throttle:

    1. Quiet PC -> returns immediately with 0 AI tokens spent.
    2. High resource utilization / flagged issue -> checks cooldown (default 60 min).
    3. Invokes cheap fast model (Claude Haiku / Gemini Flash-Lite) with live Task-Manager
       process & GPU stats to decide `full_speed | throttle_half | disable_runners | standstill_all`
       and flag root causes in plain English.
    4. Enforces hard safety floors and falls back cleanly to `base_decision` if offline.
    """
    resolved_home = home or vanilla_home()
    agent = agent_override or cfg.user.primary_agent
    cheap_model = cheap_model_for(cfg, agent)
    triggered = is_high_resource_trigger(snap, base_decision, issues)

    meta: dict[str, Any] = {
        "triggered_by_high_load": triggered,
        "cheap_model": f"{agent.value}/{cheap_model}",
        "ai_invoked": False,
        "cooldown_skipped": False,
        "agentic_action": None,
        "user_alert": "",
    }

    if not cfg.resource_guard.agentic_autothrottle or skip_agent:
        return base_decision, meta
    if not triggered and not force_ai:
        return base_decision, meta
    if not _cooldown_allows_agentic(resolved_home, cfg.resource_guard.agentic_cooldown_min, force=force_ai):
        meta["cooldown_skipped"] = True
        return base_decision, meta
    if dry_run and ai_caller is None:
        meta["note"] = "dry-run: would invoke cheap agentic auto-throttle on high load"
        return base_decision, meta

    top_procs = [
        f"{p.name}(pid={p.pid}, cpu={p.cpu_pct}%, ram={p.ram_mb:.0f}MB)"
        for p in snap.top_cpu_processes[:6]
    ]
    gpu_txt = [
        f"{g.name}: util={g.utilization_pct}%, vram={g.vram_used_pct}%, temp={g.temperature_c}C"
        for g in snap.gpus
    ]
    prompt = (
        f"{cfg.tools.core_instruction}\n"
        "You are Vanilla's event-driven Auto-Throttle controller triggered by high host resource utilization.\n"
        "Choose the best action for Vanilla's background Docker runners & lanes to privilege the user's PC/gaming.\n"
        "Respond with ONLY a single JSON object (no markdown fences) with keys:\n"
        '  {"action": "full_speed|throttle_half|disable_runners|standstill_all", '
        '"reason": "short plain-English reason", '
        '"suspected_cause": "e.g. unlisted game, video render, RAM leak, or benign spike", '
        '"user_alert": "optional short alert if a stuck/overheating process needs user attention, else empty"}\n\n'
        f"CPU: {snap.cpu_pct}% | RAM free: {snap.ram_available_gb}/{snap.ram_total_gb} GB | Swap: {snap.swap_used_pct}%\n"
        f"GPU: {gpu_txt or ['none']} | Detected foreground apps: {snap.detected_foreground_apps}\n"
        f"Top processes: {', '.join(top_procs)}\n"
        f"Rule-based baseline: {base_decision.state} ({'; '.join(base_decision.reasons)})\n"
        f"Diagnostics: {[f'{i.severity}:{i.title}' for i in issues]}\n"
    )

    raw_output = ""
    if ai_caller is not None:
        raw_output = ai_caller(prompt, cheap_model, agent)
        meta["ai_invoked"] = True
    else:
        backend = get_backend(agent)
        if backend.find_binary():
            res = backend.run(
                AgentRunRequest(
                    prompt=prompt,
                    cwd=resolved_home,
                    mode=RunMode.READ_ONLY,
                    model=cheap_model,
                    session_name="agentic-autothrottle",
                )
            )
            raw_output = (res.stdout or "").strip()
            meta["ai_invoked"] = True

    parsed = parse_agentic_throttle_response(raw_output)
    if parsed:
        meta["agentic_action"] = parsed
        meta["user_alert"] = parsed["user_alert"]
        _record_agentic_invocation(resolved_home, {"model": meta["cheap_model"], **parsed})
        final_decision = apply_agentic_decision_with_safety_floor(base_decision, snap, cfg, parsed)
        return final_decision, meta

    if meta["ai_invoked"]:
        _record_agentic_invocation(resolved_home, {"model": meta["cheap_model"], "fallback": base_decision.state})
    return base_decision, meta


def run_hourly_resource_check(
    cfg: VanillaConfig,
    *,
    skip_agent: bool = False,
    force_ai: bool = False,
    dry_run: bool = False,
    agent_override: AgentName | None = None,
    home: Path | None = None,
    runner_fn: Callable[[list[str]], tuple[int, str]] | None = None,
    ai_caller: Callable[[str, str, AgentName], str] | None = None,
) -> dict[str, Any]:
    """Run the Resource Monitor + event-driven cheap Agentic Auto-Throttle + Docker Runner sync.

    Token economy:
      - Quiet PC -> deterministic Python checks resources & re-enables stopped runners (0 AI tokens).
      - High utilization / flagged issue -> triggers cheap fast model (Claude Haiku / Gemini Flash-Lite)
        subject to cooldown to classify the workload (e.g. unlisted game vs stuck process) and choose
        whether to throttle, disable runners (`docker stop`), or go to full standstill.
    """
    resolved_home = home or vanilla_home()
    anchor = Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else Path.cwd()
    now = clock_now()

    snap = sample_system_resources(cfg.resource_guard, disk_path=anchor, home=resolved_home)
    base_decision = evaluate_throttle(
        snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers
    )
    issues = diagnose_system_issues(snap, cfg.resource_guard)
    # Debounce brief CPU/GPU spikes (30s) & apply recovery hysteresis BEFORE invoking cheap AI
    debounced_decision, recovery_meta = apply_recovery_hysteresis(snap, base_decision, cfg, home=resolved_home)
    decision, agentic_meta = trigger_agentic_autothrottle(
        cfg,
        snap,
        debounced_decision,
        issues,
        force_ai=force_ai,
        skip_agent=skip_agent,
        dry_run=dry_run,
        agent_override=agent_override,
        home=resolved_home,
        ai_caller=ai_caller,
    )
    # Vendor-proof CI routing: if on GitHub's free monthly cloud gift, keep local runners stopped (0% PC load!)
    quota = probe_github_actions_quota(cfg)
    ci_routing = decide_ci_routing(cfg, quota, home=resolved_home)
    effective_sync_decision = decision
    if cfg.local_runners.routing_mode == "cloud_first_local_fallback" and not ci_routing.should_local_runners_be_active:
        effective_sync_decision = ThrottleDecision(
            state="standstill",
            recommended_workers=decision.recommended_workers,
            allow_gpu_librarian=decision.allow_gpu_librarian,
            low_priority=decision.low_priority,
            reasons=[ci_routing.reason],
        )
    sync_res = sync_runners_with_throttle(cfg, effective_sync_decision, dry_run=dry_run, runner_fn=runner_fn)

    reports_dir = resolved_home / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / "hourly-resources-latest.md"
    lines = [
        f"# Resource & Auto-Throttle Check — {now['local_human']}",
        "",
        f"- **Auto-Throttle State:** `{decision.state.upper()}` ({'; '.join(decision.reasons)})",
        f"- **Host:** CPU {snap.cpu_pct:.1f}% | RAM {snap.ram_available_gb:.1f}/{snap.ram_total_gb:.1f} GB free | Disk {snap.disk_free_gb:.1f} GB free",
        f"- **Managed Runners:** {sync_res['containers_seen']} seen | {len(sync_res['actions'])} action(s)",
        f"- **Event-Driven Agentic Triage:** `{agentic_meta['cheap_model']}` "
        f"(high_load_triggered={agentic_meta['triggered_by_high_load']}, invoked={agentic_meta['ai_invoked']}, cooldown_skipped={agentic_meta['cooldown_skipped']})",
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
    if agentic_meta.get("agentic_action"):
        act = agentic_meta["agentic_action"]
        lines += [
            "",
            f"## Agentic Auto-Throttle Decision ({agentic_meta['cheap_model']})",
            f"- **Action:** `{act['action']}`",
            f"- **Suspected Cause:** {act['suspected_cause'] or 'n/a'}",
            f"- **Reason:** {act['reason'] or 'n/a'}",
        ]
        if act.get("user_alert"):
            lines.append(f"- **User Alert:** {act['user_alert']}")
    lines.append("")
    report_path.write_text("\n".join(lines), encoding="utf-8")

    return {
        "checked_at": now["local_iso"],
        "state": decision.state,
        "cheap_model": agentic_meta["cheap_model"],
        "triggered_by_high_load": agentic_meta["triggered_by_high_load"],
        "ai_invoked": agentic_meta["ai_invoked"],
        "cooldown_skipped": agentic_meta["cooldown_skipped"],
        "agentic_action": agentic_meta["agentic_action"],
        "user_alert": agentic_meta["user_alert"],
        "ci_routing": ci_routing.__dict__,
        "recovery": recovery_meta,
        "actions": sync_res["actions"],
        "diagnostics_count": len(issues),
        "report_path": str(report_path),
    }


def render_hourly_runner_schedule(cfg: VanillaConfig) -> dict[str, Any]:
    """Generate once-per-hour OS schedule commands (cron, systemd timer, Windows Task Scheduler)."""
    mins = max(5, min(1440, cfg.local_runners.hourly_check_interval_min))
    cron_expr = "0 * * * *" if mins == 60 else (f"*/{mins} * * * *" if mins < 60 else f"0 */{max(1, mins // 60)} * * *")
    cmd = "vanilla runners hourly"
    macos_launchd = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        "  <key>Label</key><string>dev.vanilla.hourly-runners</string>\n"
        "  <key>ProgramArguments</key><array><string>vanilla</string><string>runners</string><string>hourly</string></array>\n"
        f"  <key>StartInterval</key><integer>{mins * 60}</integer>\n"
        "</dict></plist>\n"
    )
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
        "macos_launchd_plist": macos_launchd,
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
    agentic: bool = True,
    dry_run: bool = False,
    home: Path | None = None,
    log_fn: Any = print,
    runner_fn: Callable[[list[str]], tuple[int, str]] | None = None,
    ai_caller: Callable[[str, str, AgentName], str] | None = None,
) -> dict[str, Any]:
    """Run the live Resource Monitor <-> Local Docker Runners feedback loop.

    Uses 0 AI tokens while the PC is calm; the moment high resource utilization or a diagnostic
    issue trips, fires the event-driven cheap agentic auto-throttle (Haiku / Flash-Lite, subject
    to cooldown) and applies its safe disable/throttle/re-enable decision to Vanilla's runners.
    """
    resolved_home = home or vanilla_home()
    anchor = Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else Path.cwd()
    last_result: dict[str, Any] = {}
    while True:
        snap = sample_system_resources(cfg.resource_guard, disk_path=anchor, home=resolved_home)
        base_decision = evaluate_throttle(
            snap, cfg.resource_guard, base_workers=cfg.hardware.recommended_test_workers
        )
        issues = diagnose_system_issues(snap, cfg.resource_guard)
        # Debounce brief <30s spikes first so transient bursts never trip brakes or burn AI tokens
        debounced_decision, recovery_meta = apply_recovery_hysteresis(snap, base_decision, cfg, home=resolved_home)
        decision, agentic_meta = trigger_agentic_autothrottle(
            cfg,
            snap,
            debounced_decision,
            issues,
            skip_agent=not agentic,
            dry_run=dry_run,
            home=resolved_home,
            ai_caller=ai_caller,
        )
        res = sync_runners_with_throttle(cfg, decision, dry_run=dry_run, runner_fn=runner_fn)
        res["agentic"] = agentic_meta
        res["recovery"] = recovery_meta
        last_result = res
        if recovery_meta.get("gas_pedal_applied"):
            log_fn(
                f"[runners-feedback] GAS PEDAL -> FULL SPEED: "
                f"{len(res['actions'])} runner action(s) ({'; '.join(decision.reasons)})"
            )
        elif res["actions"] or agentic_meta["ai_invoked"]:
            log_fn(
                f"[runners-feedback] state={decision.state.upper()} | "
                f"agentic_invoked={agentic_meta['ai_invoked']} -> "
                f"{len(res['actions'])} container action(s) ({'; '.join(decision.reasons)})"
            )
            if agentic_meta.get("user_alert"):
                log_fn(f"[runners-alert] {agentic_meta['user_alert']}")
        elif once:
            log_fn(
                f"[runners-feedback] state={decision.state.upper()} | "
                f"managed_containers={res['containers_seen']} | docker_ready={res['docker_ready']} | "
                f"agentic_triggered={agentic_meta['triggered_by_high_load']}"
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


# ------------------------------------------------------------------ Cloud-First + Local-Fallback CI Routing
# Vendor-proof: NEVER locks the user into any hardcoded GitHub allowance (2,000 min can change anytime).
# 1. Probes live GitHub Actions billing API (`included_minutes`, `total_minutes_used`, `total_paid_minutes_used`)
#    so plan upgrades (Free -> Pro -> Team) or Microsoft/GitHub policy changes are picked up automatically.
# 2. Watches real PR/workflow failure signals (spending-limit / billing block errors) as a zero-API fallback.
# 3. Automatically returns to GitHub's fresh monthly free allowance on the account's billing reset day and
#    stops local Docker runners (`docker stop`) so your gaming PC stays at 0% CI overhead.

BILLING_BLOCK_PATTERNS: tuple[str, ...] = (
    "spending limit needs to be increased",
    "recent account payments have failed",
    "no remaining included minutes",
    "actions billing",
    "minutes quota exceeded",
)


@dataclass
class GitHubQuotaProbe:
    source: str  # "github_api" | "workflow_failure_fallback" | "offline"
    repo_is_public: bool = False
    included_minutes: float | None = None
    total_minutes_used: float | None = None
    total_paid_minutes_used: float | None = None
    billing_reset_day: int | None = None
    billing_block_detected: bool = False
    failed_pr_run_ids: list[int] = field(default_factory=list)
    note: str = ""


@dataclass
class CiRoutingDecision:
    target: Literal["cloud", "local_fallback"]
    should_local_runners_be_active: bool
    reason: str
    live_included_minutes: float | None = None
    live_used_minutes: float | None = None
    billing_reset_day: int | None = None
    rerun_commands: list[str] = field(default_factory=list)


def _extract_repo_owner_name(remote: str) -> tuple[str, str]:
    m = re.search(r"github\.com[:/]([^/]+)/([^/.]+)", remote or "")
    if not m:
        return "", ""
    return m.group(1), m.group(2)


def _ci_routing_state_file(home: Path) -> Path:
    d = home / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "ci-routing-state.json"


def probe_github_actions_quota(
    cfg: VanillaConfig,
    *,
    gh_fn: Callable[[list[str]], tuple[int, str]] | None = None,
) -> GitHubQuotaProbe:
    """Query live GitHub Actions included/used/paid minutes, account creation day, repo visibility,
    and any billing-blocked workflow failures — zero hardcoded vendor allowance lock-in.
    """
    if gh_fn is None and (os.environ.get("VANILLA_SKIP_GH") == "1" or not shutil.which("gh")):
        return GitHubQuotaProbe(
            source="offline",
            billing_reset_day=cfg.local_runners.billing_reset_day,
            note="Offline / `gh` CLI unavailable — using configured reset day & failure fallback.",
        )

    def _gh(args: list[str]) -> tuple[int, str]:
        if gh_fn is not None:
            return gh_fn(args)
        try:
            proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=12)
            return proc.returncode, (proc.stdout or proc.stderr or "").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    owner, repo_name = _extract_repo_owner_name(cfg.project.remote if cfg.project else "")
    is_public = False
    reset_day = cfg.local_runners.billing_reset_day
    included: float | None = None
    used: float | None = None
    paid: float | None = None
    source = "workflow_failure_fallback"

    # 1. Check repo visibility (public repos ALWAYS get unlimited free cloud runners and must NOT use home runners)
    if owner and repo_name:
        rc_v, out_v = _gh(["api", f"repos/{owner}/{repo_name}", "--jq", ".private"])
        if rc_v == 0 and out_v.strip().lower() == "false":
            is_public = True

    # 2. Auto-detect personal account creation day if billing_reset_day isn't configured yet
    if reset_day is None:
        rc_u, out_u = _gh(["api", "user", "--jq", ".created_at"])
        if rc_u == 0 and out_u.strip():
            try:
                dt = datetime.fromisoformat(out_u.strip().replace("Z", "+00:00"))
                reset_day = dt.day
            except ValueError:
                pass

    # 3. Live billing API probe (discovers Free/Pro/Team/Enterprise upgrades & GitHub policy changes automatically!)
    if owner:
        for endpoint in (
            f"users/{owner}/settings/billing/actions",
            f"orgs/{owner}/settings/billing/actions",
        ):
            rc_b, out_b = _gh(["api", endpoint])
            if rc_b == 0 and out_b.strip():
                try:
                    data = json.loads(out_b)
                    if "included_minutes" in data or "total_minutes_used" in data:
                        included = float(data.get("included_minutes", 0.0))
                        used = float(data.get("total_minutes_used", 0.0))
                        paid = float(data.get("total_paid_minutes_used", 0.0))
                        source = "github_api"
                        break
                except (ValueError, TypeError):
                    pass

    # 4. Reality check: scan recent failed workflow runs for billing / spending-limit block messages
    billing_blocked = False
    failed_ids: list[int] = []
    if owner and repo_name and not is_public:
        rc_r, out_r = _gh(
            [
                "api",
                f"repos/{owner}/{repo_name}/actions/runs?status=failure&per_page=5",
            ]
        )
        if rc_r == 0 and out_r.strip():
            try:
                runs = (json.loads(out_r) or {}).get("workflow_runs") or []
                for run in runs[:5]:
                    rid = run.get("id")
                    # Check run annotations / summary text if present
                    blob = json.dumps(run).lower()
                    if any(pat in blob for pat in BILLING_BLOCK_PATTERNS):
                        billing_blocked = True
                        if isinstance(rid, int):
                            failed_ids.append(rid)
            except ValueError:
                pass

    return GitHubQuotaProbe(
        source=source,
        repo_is_public=is_public,
        included_minutes=included,
        total_minutes_used=used,
        total_paid_minutes_used=paid,
        billing_reset_day=reset_day,
        billing_block_detected=billing_blocked,
        failed_pr_run_ids=failed_ids,
        note=(
            f"Live GitHub API: {used:.0f}/{included:.0f} included min used (paid={paid:.0f})."
            if (included is not None and used is not None and paid is not None)
            else "Using live workflow-failure & reset-day detection (billing API unavailable or restricted)."
        ),
    )


def _billing_cycle_key(today: date, reset_day: int | None) -> str:
    """Return a unique cycle string (YYYY-MM) that flips on `reset_day` each month."""
    rday = max(1, min(28, reset_day or 1))
    if today.day >= rday:
        return f"{today.year:04d}-{today.month:02d}"
    # Still inside previous month's billing cycle
    prev_m = today.month - 1 or 12
    prev_y = today.year - 1 if today.month == 1 else today.year
    return f"{prev_y:04d}-{prev_m:02d}"


def decide_ci_routing(
    cfg: VanillaConfig,
    quota: GitHubQuotaProbe,
    *,
    today: date | None = None,
    home: Path | None = None,
) -> CiRoutingDecision:
    """Decide whether CI should run on GitHub's cloud (`ubuntu-latest`) or fall back to local Docker runners.

    Adapts automatically when:
      - User upgrades GitHub plan (live `included_minutes` increases -> returns to cloud automatically!)
      - User buys paid minutes (`allow_paid_github_overage=True` or cloud succeeds -> stays on cloud!)
      - GitHub changes its policy/free cap (live API + real failure detection -> zero hardcoded lock-in!)
      - Monthly billing cycle resets on `billing_reset_day` -> clears fallback latch, returns to cloud & stops local runners!
    """
    resolved_home = home or vanilla_home()
    cur_date = today or datetime.now(UTC).date()
    mode = cfg.local_runners.routing_mode
    reset_day = quota.billing_reset_day or cfg.local_runners.billing_reset_day
    cycle = _billing_cycle_key(cur_date, reset_day)

    sfile = _ci_routing_state_file(resolved_home)
    prev: dict[str, Any] = {}
    if sfile.exists():
        try:
            prev = json.loads(sfile.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            prev = {}

    # On a fresh billing cycle (reset day reached!), automatically clear any prior month's fallback latch
    latched_fallback = prev.get("cycle") == cycle and bool(prev.get("local_fallback_latched"))

    # Safety rule: public repos ALWAYS get unlimited free GitHub cloud runners and must NEVER run home runners
    if quota.repo_is_public:
        sfile.write_text(json.dumps({"cycle": cycle, "local_fallback_latched": False}, indent=2) + "\n", encoding="utf-8")
        return CiRoutingDecision(
            target="cloud",
            should_local_runners_be_active=False,
            reason="Public repository: GitHub-hosted cloud runners are unlimited & free (and home self-hosted runners are unsafe on public PRs).",
            live_included_minutes=quota.included_minutes,
            live_used_minutes=quota.total_minutes_used,
            billing_reset_day=reset_day,
        )

    if mode == "cloud_only":
        return CiRoutingDecision(
            target="cloud",
            should_local_runners_be_active=False,
            reason="Routing mode is `cloud_only` — keeping local Docker runners off.",
            live_included_minutes=quota.included_minutes,
            live_used_minutes=quota.total_minutes_used,
            billing_reset_day=reset_day,
        )

    if mode == "local_always":
        return CiRoutingDecision(
            target="local_fallback",
            should_local_runners_be_active=True,
            reason="Routing mode is `local_always` — using local Docker runners (guarded by auto-throttle).",
            live_included_minutes=quota.included_minutes,
            live_used_minutes=quota.total_minutes_used,
            billing_reset_day=reset_day,
        )

    # Default mode: `cloud_first_local_fallback`
    rerun_cmds = [
        "gh workflow run ci.yml -f runner=self-hosted"
        + (f"  # rerun blocked run #{rid}" if rid else "")
        for rid in (quota.failed_pr_run_ids[:3] or [0])
    ]

    # Case A: Real billing/spending-limit block detected on a workflow run -> ALWAYS fall back locally
    if quota.billing_block_detected:
        sfile.write_text(json.dumps({"cycle": cycle, "local_fallback_latched": True}, indent=2) + "\n", encoding="utf-8")
        return CiRoutingDecision(
            target="local_fallback",
            should_local_runners_be_active=True,
            reason=(
                "GitHub blocked a cloud workflow (spending limit / included minutes exhausted) — "
                "activating local Docker runners to rerun failed PRs at $0 until next reset day or plan upgrade."
            ),
            live_included_minutes=quota.included_minutes,
            live_used_minutes=quota.total_minutes_used,
            billing_reset_day=reset_day,
            rerun_commands=rerun_cmds,
        )

    # Case B: Live GitHub API returned actual included & used minutes (zero lock-in to 2,000!)
    if quota.included_minutes is not None and quota.total_minutes_used is not None:
        # User upgraded plan or new cycle gave fresh headroom -> auto-return to cloud & stop local runners!
        threshold = quota.included_minutes * cfg.local_runners.fallback_threshold_pct
        if quota.included_minutes > 0 and quota.total_minutes_used < threshold:
            sfile.write_text(json.dumps({"cycle": cycle, "local_fallback_latched": False}, indent=2) + "\n", encoding="utf-8")
            rem = quota.included_minutes - quota.total_minutes_used
            return CiRoutingDecision(
                target="cloud",
                should_local_runners_be_active=False,
                reason=(
                    f"Using GitHub's live free allowance ({quota.total_minutes_used:.0f}/{quota.included_minutes:.0f} min used, "
                    f"{rem:.0f} min remaining) — keeping local Docker runners stopped so your PC has 0% CI load."
                ),
                live_included_minutes=quota.included_minutes,
                live_used_minutes=quota.total_minutes_used,
                billing_reset_day=reset_day,
            )

        # Included minutes reached/exceeded:
        # If user explicitly allows paid overage (bought minutes) and cloud isn't blocked -> stay on cloud!
        if cfg.local_runners.allow_paid_github_overage:
            sfile.write_text(json.dumps({"cycle": cycle, "local_fallback_latched": False}, indent=2) + "\n", encoding="utf-8")
            return CiRoutingDecision(
                target="cloud",
                should_local_runners_be_active=False,
                reason=(
                    f"Included allowance reached ({quota.total_minutes_used:.0f}/{quota.included_minutes:.0f} min), "
                    "and `allow_paid_github_overage=True` — continuing on GitHub cloud runners."
                ),
                live_included_minutes=quota.included_minutes,
                live_used_minutes=quota.total_minutes_used,
                billing_reset_day=reset_day,
            )

        # Otherwise preserve $0 bill -> switch to local Docker fallback!
        sfile.write_text(json.dumps({"cycle": cycle, "local_fallback_latched": True}, indent=2) + "\n", encoding="utf-8")
        return CiRoutingDecision(
            target="local_fallback",
            should_local_runners_be_active=True,
            reason=(
                f"Live GitHub included allowance nearly/fully used ({quota.total_minutes_used:.0f}/{quota.included_minutes:.0f} min) — "
                "activating local Docker runners to keep CI at $0 until reset day (or plan upgrade)."
            ),
            live_included_minutes=quota.included_minutes,
            live_used_minutes=quota.total_minutes_used,
            billing_reset_day=reset_day,
            rerun_commands=rerun_cmds,
        )

    # Case C: Offline / billing API restricted -> honor current cycle latch (which auto-clears on reset day!)
    if latched_fallback:
        return CiRoutingDecision(
            target="local_fallback",
            should_local_runners_be_active=True,
            reason=(
                f"Local fallback active for billing cycle `{cycle}` (resets automatically on day {reset_day or 1} of next cycle)."
            ),
            billing_reset_day=reset_day,
            rerun_commands=rerun_cmds,
        )

    return CiRoutingDecision(
        target="cloud",
        should_local_runners_be_active=False,
        reason=(
            "Defaulting to GitHub's free monthly cloud allowance (0% PC load); "
            "will switch to local Docker runners automatically if the cap is hit or a PR fails with a billing block."
        ),
        billing_reset_day=reset_day,
    )
