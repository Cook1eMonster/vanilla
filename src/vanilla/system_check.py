"""Weekly System Check: what changed on this computer since last week (hardware and software).

Deterministic and read-only — no AI, no installs, no settings touched. It re-reads the hardware
and installed software, compares them with last week's snapshot, compares the stored settings
with what this hardware would be given today, and writes a plain-English report. Findings go to
the improvement ledger so the weekly agents and the owner can decide what to act on.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from vanilla.config import EnvironmentProfile, HardwareProfile, VanillaConfig, vanilla_home
from vanilla.discovery import discover_environment, discover_hardware
from vanilla.governance import GapProposal, persist_and_render_gaps
from vanilla.local_runners import compute_optimal_runner_plan
from vanilla.tools.clock import clock_now
from vanilla.tools.external_librarian import ExternalStatus, is_loopback_url, probe_librarian_server

SNAPSHOT_FILENAME = "system-snapshot.json"
REPORT_FILENAME = "weekly-system-check.md"

# Python packages worth watching: Vanilla itself, its core stack, and the optional Librarian stacks.
WATCHED_PACKAGES: tuple[str, ...] = (
    "vanilla-harness",
    "langgraph",
    "mcp",
    "numpy",
    "torch",
    "sentence-transformers",
    "transformers",
    "fastembed",
    "onnxruntime",
)
NOT_INSTALLED = "not installed"
NOT_FOUND = "not found"
NO_GPU = "none"

LIBRARIAN_SERVER_FACT = "GPU Librarian server"

PackagesFn = Callable[[tuple[str, ...]], dict[str, str]]
LibrarianProbeFn = Callable[[str], ExternalStatus]


@dataclass
class SystemChange:
    area: str  # "hardware" | "software" | "setting"
    item: str
    before: str
    after: str
    meaning: str
    suggestion: str = ""


def installed_package_versions(names: tuple[str, ...] = WATCHED_PACKAGES) -> dict[str, str]:
    """Read installed versions from package metadata, without importing the packages."""
    versions: dict[str, str] = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = NOT_INSTALLED
    return versions


def _gpu_text(hw: HardwareProfile) -> str:
    if not hw.gpus:
        return NO_GPU
    return "; ".join(f"{g.name} ({g.vram_mb} MB)" if g.vram_mb else g.name for g in hw.gpus)


def _gpu_driver_text(hw: HardwareProfile) -> str:
    drivers = [g.driver for g in hw.gpus if g.driver]
    return "; ".join(drivers) if drivers else NO_GPU


def _hardware_facts(hw: HardwareProfile) -> dict[str, str]:
    return {
        "CPU": f"{hw.cpu_model} ({hw.cpu_physical_cores} cores / {hw.cpu_logical_cores} threads)",
        "RAM": f"{hw.ram_total_gb:.1f} GB",
        "Disk size": f"{hw.disk_total_gb:.0f} GB",
        "GPU": _gpu_text(hw),
        "GPU driver": _gpu_driver_text(hw),
    }


def _environment_facts(env: EnvironmentProfile) -> dict[str, str]:
    facts = {
        "Operating system": f"{env.os_name} {env.os_release}".strip(),
        "Python": env.python_version,
    }
    for name in sorted(env.tools):
        tool = env.tools[name]
        facts[f"Tool: {name}"] = (tool.version or "installed") if tool.installed else NOT_FOUND
    return facts


def take_system_snapshot(
    hw: HardwareProfile,
    env: EnvironmentProfile,
    *,
    packages: dict[str, str] | None = None,
    taken_at: str | None = None,
    extra_software: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Flatten the current hardware and software into comparable text facts.

    Holds model names and version numbers only — no hostname, user name or file paths.
    """
    software = _environment_facts(env)
    for name, version in sorted((packages if packages is not None else installed_package_versions()).items()):
        software[f"Package: {name}"] = version
    software.update(extra_software or {})
    return {
        "taken_at": taken_at or datetime.now(UTC).isoformat(timespec="seconds"),
        "source": "system check",
        "hardware": _hardware_facts(hw),
        "software": software,
    }


def snapshot_from_config(cfg: VanillaConfig) -> dict[str, Any] | None:
    """Baseline for the very first check: what onboarding recorded. None when nothing was recorded."""
    if cfg.hardware.ram_total_gb <= 0:
        return None
    software = _environment_facts(cfg.environment) if cfg.environment.tools else {}
    return {
        "taken_at": "",
        "source": "onboarding record",
        "hardware": _hardware_facts(cfg.hardware),
        "software": software,
    }


def _snapshot_path(home: Path) -> Path:
    return home / SNAPSHOT_FILENAME


def load_snapshots(home: Path) -> dict[str, Any]:
    """Return {"current": ..., "previous": ...} from disk, tolerating a missing or damaged file."""
    path = _snapshot_path(home)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _hardware_meaning(item: str) -> tuple[str, str]:
    if item == "RAM":
        return (
            "Memory decides how many build lanes and test workers this computer can run at once.",
            "vanilla benchmark --save",
        )
    if item == "GPU":
        return (
            "The graphics card decides which Librarian profile this computer qualifies for.",
            "vanilla benchmark --save",
        )
    if item == "GPU driver":
        return (
            "GPU software (PyTorch/CUDA) has to match the driver version.",
            "vanilla setup",
        )
    if item == "CPU":
        return (
            "The processor decides how many build lanes and test workers this computer can run at once.",
            "vanilla benchmark --save",
        )
    return ("Storage size changed.", "vanilla maintain")


def _software_meaning(item: str, before: str, after: str) -> tuple[str, str]:
    if item == LIBRARIAN_SERVER_FACT:
        if after == "running":
            return ("The GPU Librarian (embeddings + reranker) is available on this computer.", "vanilla tools librarian")
        return (
            "Searches fall back to built-in keyword search until the GPU Librarian is started again.",
            "vanilla tools librarian",
        )
    absent = (NOT_FOUND, NOT_INSTALLED)
    if after in absent:
        return (f"{item.split(': ', 1)[-1]} is no longer available on this computer.", "vanilla setup")
    if before in absent:
        return (f"{item.split(': ', 1)[-1]} is now available on this computer.", "")
    return ("Version changed.", "")


def diff_snapshots(before: dict[str, Any] | None, after: dict[str, Any]) -> list[SystemChange]:
    """Compare two snapshots. A fact is only compared when both snapshots recorded it,
    so a first check or a newly watched item never shows up as a false change."""
    if not before:
        return []
    changes: list[SystemChange] = []
    for area in ("hardware", "software"):
        old_facts: dict[str, str] = before.get(area) or {}
        new_facts: dict[str, str] = after.get(area) or {}
        for item, new_value in new_facts.items():
            if item not in old_facts or old_facts[item] == new_value:
                continue
            old_value = old_facts[item]
            meaning, suggestion = (
                _hardware_meaning(item) if area == "hardware" else _software_meaning(item, old_value, new_value)
            )
            changes.append(SystemChange(area, item, old_value, new_value, meaning, suggestion))
    return changes


def detect_setting_drift(
    cfg: VanillaConfig,
    hw: HardwareProfile,
    *,
    librarian_server_running: bool = False,
) -> list[SystemChange]:
    """Stored settings that no longer match what this computer offers today."""
    drift: list[SystemChange] = []
    if librarian_server_running and cfg.tools.librarian_mode == "builtin":
        drift.append(
            SystemChange(
                "setting",
                "Librarian mode",
                "builtin (keyword search)",
                "external (the GPU Librarian is running here)",
                "A GPU Librarian with embeddings and a reranker is running on this computer, but Vanilla is "
                "set to keyword search only. In external mode keyword search stays as the fallback.",
                "vanilla tools librarian external",
            )
        )

    stored = cfg.hardware
    if stored.ram_total_gb <= 0:
        return drift  # no hardware was ever recorded, so there is nothing else to drift from

    def _add(item: str, before: object, after: object, meaning: str, suggestion: str) -> None:
        if str(before) != str(after):
            drift.append(SystemChange("setting", item, str(before), str(after), meaning, suggestion))

    _add(
        "Recommended build lanes",
        stored.recommended_max_lanes,
        hw.recommended_max_lanes,
        "The stored lane limit was sized for different hardware.",
        "vanilla benchmark --save",
    )
    _add(
        "Test workers per lane",
        stored.recommended_test_workers,
        hw.recommended_test_workers,
        "Lanes use the stored number unless a lane sets its own.",
        "vanilla benchmark --save",
    )
    _add(
        "Librarian device",
        stored.recommended_librarian_device,
        hw.recommended_librarian_device,
        "The stored Librarian device was chosen for different hardware.",
        "vanilla benchmark --save",
    )
    if hw.benchmark is not None:
        _add(
            "Librarian profile",
            stored.recommended_librarian_profile.value,
            hw.recommended_librarian_profile.value,
            "This computer now qualifies for a different Librarian profile.",
            "vanilla benchmark --save",
        )

    enabled_lanes = sum(1 for lane in cfg.lanes if lane.enabled)
    if enabled_lanes > hw.recommended_max_lanes:
        drift.append(
            SystemChange(
                "setting",
                "Enabled build lanes",
                str(enabled_lanes),
                f"{hw.recommended_max_lanes} recommended",
                "More lanes are enabled than this computer comfortably runs at once.",
                "vanilla lanes list",
            )
        )

    if cfg.local_runners.enabled:
        plan = compute_optimal_runner_plan(hw)
        current = (
            f"{cfg.local_runners.runner_count} x {cfg.local_runners.cpus_per_runner:.1f} CPU / "
            f"{cfg.local_runners.memory_gb_per_runner:.0f} GB"
        )
        ideal = (
            f"{plan.recommended_count} x {plan.cpus_per_runner:.1f} CPU / {plan.memory_gb_per_runner:.0f} GB"
            if plan.feasible
            else "not recommended on this hardware"
        )
        _add(
            "Local CI runners",
            current,
            ideal,
            "Local runner sizing was computed for different hardware.",
            "vanilla runners plan --save",
        )
    return drift


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


def system_gaps(changes: list[SystemChange], drift: list[SystemChange]) -> list[GapProposal]:
    """Turn the findings that need a decision into ledger proposals.

    Hardware changes, tools or packages that disappeared, and setting drift qualify.
    Plain version bumps are reported but do not create proposals.

    Findings are grouped by the command that settles them, so one upgrade produces one
    thing to do rather than a list. While that command is still pending, later weeks
    produce the same fingerprint and the ledger does not repeat the proposal.
    """
    actionable = [
        ch
        for ch in changes
        if ch.area == "hardware" or ch.after in (NOT_FOUND, NOT_INSTALLED)
    ]
    groups: dict[str, list[SystemChange]] = {}
    for finding in [*actionable, *drift]:
        groups.setdefault(finding.suggestion or "review by hand", []).append(finding)

    gaps: list[GapProposal] = []
    for command, findings in groups.items():
        settings = [f for f in findings if f.area == "setting"]
        # The state to reach identifies the proposal: mismatched settings if any, else the changes.
        target = settings or findings
        listing = "; ".join(f"{f.item} {f.before} → {f.after}" for f in findings)
        meanings = " ".join(dict.fromkeys(f.meaning for f in findings))
        how = f"Run `{command}`." if command != "review by hand" else "Review whether anything depends on it."
        gaps.append(
            GapProposal(
                role="system",
                fingerprint="gap:system:" + _slug(command) + ":" + _slug("|".join(f"{f.item}={f.after}" for f in target)),
                problem=f"This computer changed: {listing}",
                evidence=f"Weekly system check measured: {listing}.",
                immediate_fix=f"{how} {meanings}",
                structural_prevention="Keep the weekly system check enabled so hardware and software changes are noticed within a week.",
                category="tooling" if all(f.area == "software" for f in findings) else "hardware",
            )
        )
    return gaps


def _change_lines(changes: list[SystemChange]) -> list[str]:
    lines: list[str] = []
    for ch in changes:
        tail = f" Suggested: `{ch.suggestion}`." if ch.suggestion else ""
        lines.append(f"- **{ch.item}:** {ch.before} → {ch.after}. {ch.meaning}{tail}")
    return lines


def render_system_check_markdown(
    cfg: VanillaConfig,
    hw: HardwareProfile,
    snapshot: dict[str, Any],
    baseline: dict[str, Any] | None,
    changes: list[SystemChange],
    drift: list[SystemChange],
    *,
    date_str: str,
) -> str:
    if baseline is None:
        compared = "nothing yet — this is the first check, so it only records the starting point"
    elif baseline.get("taken_at"):
        compared = f"the check from {str(baseline['taken_at'])[:10]}"
    else:
        compared = "what onboarding recorded"

    lines = [
        f"# Weekly System Check — {date_str}",
        "",
        f"- **Checked:** {clock_now()['local_human']}",
        f"- **Compared with:** {compared}",
        "- **AI used:** none (measured by plain Python; nothing was installed or changed)",
        "",
        "## What changed since the last check",
    ]
    hardware_changes = [c for c in changes if c.area == "hardware"]
    software_changes = [c for c in changes if c.area == "software"]
    if not changes:
        lines.append("- Nothing changed." if baseline is not None else "- Nothing to compare with yet.")
    if hardware_changes:
        lines += ["", "### Hardware", *_change_lines(hardware_changes)]
    if software_changes:
        lines += ["", "### Software", *_change_lines(software_changes)]

    lines += ["", "## Settings that no longer match this computer"]
    lines += _change_lines(drift) if drift else ["- All stored settings match this computer."]

    profile = hw.recommended_librarian_profile.value if hw.benchmark is not None else "not measured"
    lines += [
        "",
        "## This computer now",
        *(f"- **{item}:** {value}" for item, value in snapshot["hardware"].items()),
        f"- **Librarian profile this hardware qualifies for:** {profile}",
        f"- **Librarian mode:** {cfg.tools.librarian_mode}"
        + (
            f" ({LIBRARIAN_SERVER_FACT}: {snapshot['software'][LIBRARIAN_SERVER_FACT]})"
            if LIBRARIAN_SERVER_FACT in snapshot["software"]
            else ""
        ),
        "",
        "### Software",
        *(f"- **{item}:** {value}" for item, value in snapshot["software"].items()),
    ]
    return "\n".join(lines) + "\n"


def run_weekly_system_check(
    cfg: VanillaConfig,
    *,
    home: Path | None = None,
    hw: HardwareProfile | None = None,
    env: EnvironmentProfile | None = None,
    packages_fn: PackagesFn | None = None,
    librarian_probe: LibrarianProbeFn | None = None,
    today: str | None = None,
) -> Path:
    """Pre-flight step of the weekly routine. Writes the report, files proposals, saves the snapshot.

    Running it twice on the same day compares against the same earlier snapshot both times,
    so a second run never erases the changes the first one found.
    """
    resolved_home = home or vanilla_home()
    date_str = today or datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir = resolved_home / "reports" / date_str
    rep_dir.mkdir(parents=True, exist_ok=True)

    current_hw = hw or discover_hardware(
        Path(cfg.project.path) if (cfg.project and Path(cfg.project.path).is_dir()) else None
    )
    current_env = env or discover_environment()
    packages = (packages_fn or installed_package_versions)(WATCHED_PACKAGES)

    # One read-only `GET /health`, and only to this computer unless the owner chose external mode.
    librarian_url = cfg.tools.external_librarian_url.strip()
    server_running = False
    extra_software: dict[str, str] = {}
    if librarian_url and (is_loopback_url(librarian_url) or cfg.tools.librarian_mode == "external"):
        server_running = (librarian_probe or probe_librarian_server)(librarian_url).reachable
        extra_software[LIBRARIAN_SERVER_FACT] = "running" if server_running else "not running"

    snapshot = take_system_snapshot(
        current_hw,
        current_env,
        packages=packages,
        taken_at=f"{date_str}T{clock_now()['time']}",
        extra_software=extra_software,
    )

    stored = load_snapshots(resolved_home)
    last = stored.get("current")
    same_day_rerun = bool(last) and str(last.get("taken_at", ""))[:10] == date_str
    baseline = stored.get("previous") if same_day_rerun else last
    if baseline is None and not same_day_rerun:
        baseline = snapshot_from_config(cfg)

    changes = diff_snapshots(baseline, snapshot)
    drift = detect_setting_drift(cfg, current_hw, librarian_server_running=server_running)
    report = render_system_check_markdown(
        cfg, current_hw, snapshot, baseline, changes, drift, date_str=date_str
    )
    conclusion = persist_and_render_gaps("system", system_gaps(changes, drift), home=resolved_home, rep_dir=rep_dir)

    out_file = rep_dir / REPORT_FILENAME
    out_file.write_text(report.rstrip() + "\n" + conclusion, encoding="utf-8")
    dated_copy = resolved_home / "reports" / f"system-check-brief-{date_str}.md"
    shutil.copyfile(out_file, dated_copy)

    # `previous` is always the baseline this run compared against, so a same-day rerun reuses it.
    to_save = {"current": snapshot, "previous": baseline}
    _snapshot_path(resolved_home).write_text(json.dumps(to_save, indent=2) + "\n", encoding="utf-8")
    return dated_copy
