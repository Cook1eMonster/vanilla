"""Vanilla Resource Monitor, Auto-Throttle (Gaming Mode) & Task-Manager Diagnostics.

Keeps Vanilla completely polite on gaming desktops and everyday workstations:
  - Samples live CPU, RAM, swap, disk, GPU utilization/VRAM/temperature (`nvidia-smi`),
    and top running processes (`psutil` + optional WSL Windows `tasklist.exe` check).
  - Automatically throttles worker counts or pauses lanes & GPU Librarian to a complete
    STANDSTILL whenever the user launches a game, heavy GPU app, or host resources tighten —
    then resumes cleanly once the PC is free again.
  - Flags stuck/runaway processes, memory pressure, GPU thermal throttling, zombie processes,
    and disk crunch to help debug PC issues in plain language.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import psutil

from vanilla.config import ResourceGuardConfig, vanilla_home
from vanilla.tools.clock import clock_now

ThrottleState = Literal["full_speed", "throttled", "standstill"]


@dataclass
class GpuLiveStats:
    name: str
    utilization_pct: float
    vram_used_mb: int
    vram_total_mb: int
    vram_used_pct: float
    temperature_c: int | None = None
    power_w: float | None = None


@dataclass
class ProcessEntry:
    pid: int
    name: str
    cpu_pct: float
    ram_mb: float
    status: str = ""


@dataclass
class ResourceSnapshot:
    sampled_at: str
    cpu_pct: float
    ram_total_gb: float
    ram_available_gb: float
    ram_used_pct: float
    swap_used_pct: float
    disk_free_gb: float
    gpus: list[GpuLiveStats] = field(default_factory=list)
    gpu_processes: list[str] = field(default_factory=list)
    top_cpu_processes: list[ProcessEntry] = field(default_factory=list)
    top_ram_processes: list[ProcessEntry] = field(default_factory=list)
    detected_foreground_apps: list[str] = field(default_factory=list)
    zombie_count: int = 0
    manual_pause_active: bool = False


@dataclass
class ThrottleDecision:
    state: ThrottleState
    recommended_workers: int
    allow_gpu_librarian: bool
    low_priority: bool
    reasons: list[str] = field(default_factory=list)


@dataclass
class DiagnosticIssue:
    severity: Literal["critical", "warning", "info"]
    category: str
    title: str
    detail: str
    suggestion: str


def manual_pause_file(home: Path | None = None) -> Path:
    return (home or vanilla_home()) / "PAUSE-FOR-USER"


def set_manual_pause(paused: bool, *, home: Path | None = None) -> Path:
    """Turn manual Gaming / User-Priority Standstill Mode ON or OFF."""
    resolved = home or vanilla_home()
    p = manual_pause_file(resolved)
    p.parent.mkdir(parents=True, exist_ok=True)
    if paused:
        p.write_text(f"Paused by user at {clock_now()['local_iso']}\n", encoding="utf-8")
    else:
        p.unlink(missing_ok=True)
        # Clear recovery hold so manual resume pushes the gas pedal immediately
        (resolved / "logs" / "throttle-state.json").unlink(missing_ok=True)
    return p


def _probe_nvidia_live() -> tuple[list[GpuLiveStats], list[str]]:
    """Read live GPU utilization, VRAM, temperature, power, and active GPU apps via nvidia-smi."""
    if not shutil.which("nvidia-smi"):
        return [], []
    gpus: list[GpuLiveStats] = []
    gpu_apps: list[str] = []
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            for line in proc.stdout.strip().splitlines():
                parts = [x.strip() for x in line.split(",")]
                if len(parts) < 4:
                    continue
                try:
                    util = float(parts[1])
                    used = int(float(parts[2]))
                    total = max(1, int(float(parts[3])))
                    temp = int(float(parts[4])) if len(parts) > 4 and parts[4] not in ("", "[N/A]") else None
                    pwr = round(float(parts[5]), 1) if len(parts) > 5 and parts[5] not in ("", "[N/A]") else None
                except ValueError:
                    continue
                gpus.append(
                    GpuLiveStats(
                        name=parts[0],
                        utilization_pct=round(util, 1),
                        vram_used_mb=used,
                        vram_total_mb=total,
                        vram_used_pct=round((used / total) * 100.0, 1),
                        temperature_c=temp,
                        power_w=pwr,
                    )
                )
    except (OSError, subprocess.TimeoutExpired):
        pass

    # Query active GPU apps (safe names only, no command-line args)
    try:
        proc2 = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=process_name",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc2.returncode == 0 and proc2.stdout.strip():
            for line in proc2.stdout.strip().splitlines():
                name = Path(line.strip()).name
                if name and name not in gpu_apps:
                    gpu_apps.append(name)
    except (OSError, subprocess.TimeoutExpired):
        pass

    return gpus, gpu_apps


def _probe_windows_host_process_names() -> list[str]:
    """On WSL2, optionally read Windows host process names (fast, best-effort) to spot Windows games."""
    if os.environ.get("VANILLA_SKIP_WSL_TASKLIST") == "1":
        return []
    if "microsoft" not in platform.release().lower():
        return []
    tasklist = shutil.which("tasklist.exe")
    if not tasklist:
        return []
    try:
        proc = subprocess.run(
            [tasklist, "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=3,
        )
        if proc.returncode != 0:
            return []
        names: list[str] = []
        for line in proc.stdout.splitlines():
            if line.startswith('"'):
                img = line.split('"', 2)[1].strip()
                if img:
                    names.append(img)
        return names
    except (OSError, subprocess.TimeoutExpired):
        return []


def sample_system_resources(
    guard: ResourceGuardConfig | None = None,
    *,
    disk_path: Path | None = None,
    top_n: int = 8,
    home: Path | None = None,
) -> ResourceSnapshot:
    """Capture a lightweight Task-Manager snapshot of CPU, RAM, disk, GPU, and top processes."""
    cfg = guard or ResourceGuardConfig()
    cpu_pct = round(float(psutil.cpu_percent(interval=0.1)), 1)
    vm = psutil.virtual_memory()
    sw = psutil.swap_memory()
    anchor = disk_path if (disk_path and disk_path.exists()) else Path.home()
    du = shutil.disk_usage(str(anchor))

    procs: list[ProcessEntry] = []
    all_names: set[str] = set()
    zombies = 0

    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info", "status"]):
        try:
            info = p.info
            name = (info.get("name") or "").strip()
            if not name:
                continue
            all_names.add(name)
            st = str(info.get("status") or "")
            if st == psutil.STATUS_ZOMBIE:
                zombies += 1
            mem = info.get("memory_info")
            ram_mb = round((mem.rss / (1024**2)), 1) if mem else 0.0
            c_pct = round(float(info.get("cpu_percent") or 0.0), 1)
            procs.append(
                ProcessEntry(
                    pid=int(info.get("pid") or 0),
                    name=name,
                    cpu_pct=c_pct,
                    ram_mb=ram_mb,
                    status=st,
                )
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    # On WSL2, also check Windows host process names so games running on Windows pause WSL lanes too!
    for win_name in _probe_windows_host_process_names():
        all_names.add(win_name)

    gpus, gpu_apps = _probe_nvidia_live()
    for app_name in gpu_apps:
        all_names.add(app_name)

    watched = {w.lower().removesuffix(".exe") for w in cfg.watched_foreground_apps if w.strip()}
    detected_apps: list[str] = []
    for pname in sorted(all_names):
        low = pname.lower().removesuffix(".exe")
        # Never mistake core OS daemons (e.g. `systemd-resolved`) for user foreground apps.
        if low.startswith(("systemd-", "kworker", "kthread", "dbus-", "gvfs", "xdg-")):
            continue
        if low in watched:
            detected_apps.append(pname)

    top_cpu = sorted(procs, key=lambda x: (x.cpu_pct, x.ram_mb), reverse=True)[:top_n]
    top_ram = sorted(procs, key=lambda x: x.ram_mb, reverse=True)[:top_n]

    return ResourceSnapshot(
        sampled_at=clock_now()["local_iso"],
        cpu_pct=cpu_pct,
        ram_total_gb=round(vm.total / (1024**3), 1),
        ram_available_gb=round(vm.available / (1024**3), 1),
        ram_used_pct=round(float(vm.percent), 1),
        swap_used_pct=round(float(sw.percent), 1),
        disk_free_gb=round(du.free / (1024**3), 1),
        gpus=gpus,
        gpu_processes=gpu_apps,
        top_cpu_processes=top_cpu,
        top_ram_processes=top_ram,
        detected_foreground_apps=detected_apps,
        zombie_count=zombies,
        manual_pause_active=manual_pause_file(home).exists(),
    )


def evaluate_throttle(
    snap: ResourceSnapshot,
    guard: ResourceGuardConfig,
    *,
    base_workers: int = 2,
) -> ThrottleDecision:
    """Decide whether Vanilla lanes should run at full_speed, throttled, or complete standstill."""
    if not guard.enabled:
        return ThrottleDecision(
            state="full_speed",
            recommended_workers=max(1, base_workers),
            allow_gpu_librarian=True,
            low_priority=False,
            reasons=["Resource guard disabled in config."],
        )

    standstill_reasons: list[str] = []
    throttle_reasons: list[str] = []

    if snap.manual_pause_active:
        standstill_reasons.append("Manual Gaming/User-Priority Pause active (`vanilla resources resume` to continue).")

    if guard.pause_on_game_detected and snap.detected_foreground_apps:
        standstill_reasons.append(
            f"Gaming / heavy foreground app detected: {', '.join(snap.detected_foreground_apps[:4])}."
        )

    for g in snap.gpus:
        if g.utilization_pct >= guard.gpu_util_pause_pct:
            standstill_reasons.append(
                f"GPU busy ({g.name} at {g.utilization_pct:.0f}% util >= {guard.gpu_util_pause_pct:.0f}%) — yielding GPU completely."
            )
        elif g.vram_used_pct >= guard.gpu_vram_pause_pct:
            standstill_reasons.append(
                f"GPU VRAM busy ({g.name} at {g.vram_used_pct:.0f}% VRAM >= {guard.gpu_vram_pause_pct:.0f}%) — yielding GPU completely."
            )
        if g.temperature_c is not None and g.temperature_c >= guard.gpu_temp_warn_c:
            standstill_reasons.append(
                f"GPU thermal protection ({g.name} at {g.temperature_c}°C >= {guard.gpu_temp_warn_c}°C)."
            )

    # Scale RAM floor sensibly on 8 GB laptops / Macs (never demand 4 GB free on an 8 GB machine)
    effective_ram_floor = (
        min(guard.min_free_ram_gb, round(max(1.0, snap.ram_total_gb * 0.15), 1))
        if snap.ram_total_gb > 0
        else guard.min_free_ram_gb
    )
    if snap.ram_available_gb < effective_ram_floor:
        standstill_reasons.append(
            f"Low free RAM ({snap.ram_available_gb:.1f} GB available < {effective_ram_floor:.1f} GB floor)."
        )

    if snap.cpu_pct >= guard.cpu_pause_pct:
        standstill_reasons.append(
            f"High host CPU load ({snap.cpu_pct:.0f}% >= {guard.cpu_pause_pct:.0f}%)."
        )
    elif snap.cpu_pct >= guard.cpu_throttle_pct:
        throttle_reasons.append(
            f"Elevated host CPU load ({snap.cpu_pct:.0f}% >= {guard.cpu_throttle_pct:.0f}%) — halving lane workers & lowering priority."
        )

    if standstill_reasons:
        return ThrottleDecision(
            state="standstill",
            recommended_workers=0,
            allow_gpu_librarian=False,
            low_priority=True,
            reasons=standstill_reasons,
        )

    if throttle_reasons:
        return ThrottleDecision(
            state="throttled",
            recommended_workers=max(1, base_workers // 2),
            allow_gpu_librarian=False,
            low_priority=True,
            reasons=throttle_reasons,
        )

    return ThrottleDecision(
        state="full_speed",
        recommended_workers=max(1, base_workers),
        allow_gpu_librarian=True,
        low_priority=False,
        reasons=["Host CPU, RAM, and GPU are comfortably free."],
    )


def diagnose_system_issues(
    snap: ResourceSnapshot,
    guard: ResourceGuardConfig,
) -> list[DiagnosticIssue]:
    """Inspect the Task-Manager snapshot and flag actionable PC issues in plain language."""
    issues: list[DiagnosticIssue] = []

    if snap.ram_available_gb < guard.min_free_ram_gb:
        top_hog = snap.top_ram_processes[0] if snap.top_ram_processes else None
        hog_txt = f" Biggest consumer: `{top_hog.name}` (PID {top_hog.pid}, {top_hog.ram_mb:.0f} MB)." if top_hog else ""
        issues.append(
            DiagnosticIssue(
                severity="critical",
                category="memory",
                title="Low available RAM",
                detail=f"Only {snap.ram_available_gb:.1f} GB free of {snap.ram_total_gb:.1f} GB ({snap.ram_used_pct:.0f}% used).{hog_txt}",
                suggestion="Close unused browser tabs/heavy apps or keep Vanilla lanes paused until memory frees up.",
            )
        )

    if snap.swap_used_pct >= 65.0:
        issues.append(
            DiagnosticIssue(
                severity="warning",
                category="memory",
                title="Heavy swap/pagefile usage",
                detail=f"Swap is {snap.swap_used_pct:.0f}% full — disk paging can make games and terminals stutter.",
                suggestion="Reduce concurrent build lanes or restart long-running memory-heavy apps.",
            )
        )

    for p in snap.top_cpu_processes[:3]:
        if p.cpu_pct >= 85.0:
            issues.append(
                DiagnosticIssue(
                    severity="warning",
                    category="cpu",
                    title=f"High-CPU process: {p.name}",
                    detail=f"`{p.name}` (PID {p.pid}) is using {p.cpu_pct:.0f}% CPU and {p.ram_mb:.0f} MB RAM.",
                    suggestion="If unexpected (not a game or active build), check its logs or restart it.",
                )
            )

    for g in snap.gpus:
        if g.temperature_c is not None and g.temperature_c >= guard.gpu_temp_warn_c:
            issues.append(
                DiagnosticIssue(
                    severity="critical",
                    category="gpu",
                    title=f"High GPU temperature ({g.temperature_c}°C)",
                    detail=f"{g.name} reached {g.temperature_c}°C (util {g.utilization_pct:.0f}%, VRAM {g.vram_used_pct:.0f}%).",
                    suggestion="Vanilla has paused GPU workloads. Check fan curve, dust filters, or case airflow.",
                )
            )

    if snap.disk_free_gb < 10.0:
        issues.append(
            DiagnosticIssue(
                severity="critical",
                category="disk",
                title="Low disk space",
                detail=f"Only {snap.disk_free_gb:.1f} GB free — builds, Docker images, and games may fail or stutter.",
                suggestion="Run `vanilla maintain` to check Docker/cache leftovers and free at least 20 GB.",
            )
        )

    if snap.zombie_count >= 5:
        issues.append(
            DiagnosticIssue(
                severity="warning",
                category="processes",
                title=f"{snap.zombie_count} zombie processes detected",
                detail="Several finished child processes were not reaped by their parent.",
                suggestion="Restart the parent terminal/daemon if the count keeps growing.",
            )
        )

    if snap.detected_foreground_apps:
        issues.append(
            DiagnosticIssue(
                severity="info",
                category="gaming-mode",
                title="User foreground app active — Vanilla yielded automatically",
                detail=f"Detected: {', '.join(snap.detected_foreground_apps[:5])}.",
                suggestion="No action needed — background lanes stay paused until you finish.",
            )
        )

    return issues


def snapshot_to_dict(
    snap: ResourceSnapshot,
    decision: ThrottleDecision,
    issues: list[DiagnosticIssue],
) -> dict[str, Any]:
    return {
        "snapshot": asdict(snap),
        "throttle": asdict(decision),
        "diagnostics": [asdict(i) for i in issues],
    }
