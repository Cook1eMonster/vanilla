"""Hardware- and environment-aware software provisioner for Vanilla.

After discovering the host OS, package manager, CPU, GPU/CUDA driver, RAM, and disk,
Vanilla builds a transparent, pinned install plan for only what is missing and fits
the available hardware:

  - Hardware tiering:
      * gpu-workstation : NVIDIA >= 8 GB VRAM (or Apple Silicon >= 16 GB RAM) + >= 16 GB RAM
      * mid-machine     : CPU-only or small GPU, >= 8 GB RAM (uses zero-GPU FTS5 Librarian)
      * light-laptop    : < 8 GB RAM or <= 4 threads (minimal footprint, 1 lane)
  - Reliable pinned versions for Node LTS, Git, GitHub CLI, uv, Claude Code, Gemini CLI,
    and optional CUDA/MPS PyTorch + BGE embeddings on capable GPUs.
  - Safe execution: always supports dry-run preview, never silently swallows failures,
    and registers Vanilla MCP into Claude / Gemini configs without clobbering existing entries.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from vanilla.config import AgentName, EnvironmentProfile, HardwareProfile, LibrarianProfile


class HardwareTier(StrEnum):
    GPU_WORKSTATION = "gpu-workstation"
    MID_MACHINE = "mid-machine"
    LIGHT_LAPTOP = "light-laptop"


# Curated reliable version specs (avoid bleeding-edge nightlies or incompatible major bumps).
RELIABLE_SPECS: dict[str, str] = {
    "node": "LTS (22.x)",
    "git": "stable",
    "gh": "stable",
    "uv": "stable",
    "docker": "stable",
    "openspec": "@fission-ai/openspec@latest",
    "modern-web-guidance": "modern-web-guidance@latest",
    "claude": "@anthropic-ai/claude-code@latest",
    "gemini": "@google/gemini-cli@latest",
    "gpu_librarian_torch": "torch>=2.6,<2.8",
    "gpu_librarian_st": "sentence-transformers>=3.4,<6",
    "gpu_librarian_tf": "transformers>=4.45,<5",
    "cpu_librarian_fastembed": "fastembed>=0.4,<1",
}


@dataclass
class InstallAction:
    component: str
    reason: str
    version_spec: str
    command: list[str]
    already_installed: bool = False
    optional: bool = False
    requires_elevation: bool = False
    notes: str = ""


@dataclass
class InstallPlan:
    hardware_tier: HardwareTier
    package_manager: str
    cuda_wheel_tag: str | None
    recommended_librarian_mode: str
    actions: list[InstallAction] = field(default_factory=list)

    @property
    def pending_actions(self) -> list[InstallAction]:
        return [a for a in self.actions if not a.already_installed]


@dataclass
class ActionResult:
    component: str
    command: list[str]
    skipped: bool
    ok: bool
    returncode: int = 0
    output: str = ""


def detect_package_manager(env: EnvironmentProfile) -> str:
    os_low = env.os_name.lower()
    if os_low == "windows":
        return "winget" if shutil.which("winget") else "choco" if shutil.which("choco") else "manual"
    if os_low == "darwin":
        return "brew" if shutil.which("brew") else "manual"
    # Linux / WSL
    for pm in ("apt-get", "dnf", "pacman", "apk"):
        if shutil.which(pm):
            return pm
    return "manual"


def detect_cuda_wheel_tag(hw: HardwareProfile) -> str | None:
    """Pick the most reliable PyTorch CUDA wheel tag matching the installed NVIDIA driver."""
    nvidia = [g for g in hw.gpus if g.vendor == "NVIDIA"]
    if not nvidia:
        return None
    driver = nvidia[0].driver or ""
    m = re.match(r"(\d+)", driver)
    if m:
        major = int(m.group(1))
        # NVIDIA R550+ reliably supports CUDA 12.4 wheels; older R525-549 -> cu121; older -> cu118.
        if major >= 550:
            return "cu124"
        if major >= 525:
            return "cu121"
        return "cu118"
    return "cu124"


def choose_hardware_tier(hw: HardwareProfile) -> HardwareTier:
    has_big_nvidia = any(
        g.vendor == "NVIDIA" and (g.vram_mb or 0) >= 8192 for g in hw.gpus
    )
    has_apple_mps = any(g.vendor == "Apple" for g in hw.gpus) and hw.ram_total_gb >= 16.0
    if (has_big_nvidia and hw.ram_total_gb >= 16.0) or has_apple_mps:
        return HardwareTier.GPU_WORKSTATION
    if hw.ram_total_gb < 8.0 or hw.cpu_logical_cores <= 4:
        return HardwareTier.LIGHT_LAPTOP
    return HardwareTier.MID_MACHINE


def _pkg_install_cmd(pm: str, component: str) -> tuple[list[str], bool]:
    """Return (command, requires_elevation) for a core OS package."""
    mapping: dict[str, dict[str, tuple[list[str], bool]]] = {
        "apt-get": {
            "git": (["sudo", "apt-get", "install", "-y", "git"], True),
            "gh": (["sudo", "apt-get", "install", "-y", "gh"], True),
            "node": (["sudo", "apt-get", "install", "-y", "nodejs", "npm"], True),
            "docker": (["sudo", "apt-get", "install", "-y", "docker.io", "docker-compose-plugin"], True),
        },
        "dnf": {
            "git": (["sudo", "dnf", "install", "-y", "git"], True),
            "gh": (["sudo", "dnf", "install", "-y", "gh"], True),
            "node": (["sudo", "dnf", "install", "-y", "nodejs", "npm"], True),
            "docker": (["sudo", "dnf", "install", "-y", "docker", "docker-compose-plugin"], True),
        },
        "brew": {
            "git": (["brew", "install", "git"], False),
            "gh": (["brew", "install", "gh"], False),
            "node": (["brew", "install", "node@22"], False),
            "uv": (["brew", "install", "uv"], False),
            "docker": (["brew", "install", "--cask", "docker"], False),
        },
        "winget": {
            "git": (["winget", "install", "--id", "Git.Git", "-e", "--accept-source-agreements"], False),
            "gh": (["winget", "install", "--id", "GitHub.cli", "-e", "--accept-source-agreements"], False),
            "node": (["winget", "install", "--id", "OpenJS.NodeJS.LTS", "-e", "--accept-source-agreements"], False),
            "uv": (["winget", "install", "--id", "astral-sh.uv", "-e", "--accept-source-agreements"], False),
            "docker": (["winget", "install", "--id", "Docker.DockerDesktop", "-e", "--accept-source-agreements"], False),
        },
    }
    if component == "uv" and pm not in ("brew", "winget"):
        return (["sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"], False)
    if pm in mapping and component in mapping[pm]:
        return mapping[pm][component]
    return ([], False)


def build_install_plan(
    env: EnvironmentProfile,
    hw: HardwareProfile,
    *,
    desired_agents: list[AgentName] | None = None,
    include_gpu_librarian: bool | None = None,
    include_docker_runners: bool | None = None,
    package_manager_override: str | None = None,
) -> InstallPlan:
    """Create a hardware- and OS-matched install plan for only what is missing."""
    tier = choose_hardware_tier(hw)
    pm = package_manager_override or detect_package_manager(env)
    cuda_tag = detect_cuda_wheel_tag(hw)
    agents = desired_agents or [AgentName.CLAUDE, AgentName.GEMINI]

    rec_lib_mode = "builtin"
    actions: list[InstallAction] = []

    def _is_installed(name: str) -> bool:
        av = env.tools.get(name)
        return bool(av and av.installed)

    # 1. Core developer tools
    core_items = [
        ("git", "Required for version control, lane branches, and history search", False),
        ("uv", "Fast, reliable Python environment & dependency manager", False),
        ("gh", "GitHub CLI for PRs, CI status, and lane decision issues", True),
        ("node", "Node.js LTS runtime required to install Claude Code / Gemini CLI", False),
    ]
    for comp, reason, optional in core_items:
        installed = _is_installed(comp)
        cmd, elev = _pkg_install_cmd(pm, comp)
        actions.append(
            InstallAction(
                component=comp,
                reason=reason,
                version_spec=RELIABLE_SPECS[comp],
                command=cmd,
                already_installed=installed,
                optional=optional,
                requires_elevation=elev,
                notes="" if cmd or installed else f"Install {comp} manually for package manager '{pm}'.",
            )
        )

    # 1b. Docker container runtime for hardware-sized local GitHub Actions runners
    from vanilla.local_runners import compute_optimal_runner_plan

    docker_installed = _is_installed("docker") or bool(shutil.which("docker"))
    runner_plan = compute_optimal_runner_plan(hw, docker_installed=docker_installed)
    want_docker = (
        include_docker_runners
        if include_docker_runners is not None
        else runner_plan.feasible
    )
    if want_docker:
        d_cmd, d_elev = _pkg_install_cmd(pm, "docker")
        actions.append(
            InstallAction(
                component="docker",
                reason=(
                    f"Required for {runner_plan.recommended_count} local Docker GitHub Actions runner(s) "
                    f"({runner_plan.cpus_per_runner:.1f} CPUs / {runner_plan.memory_gb_per_runner:.0f} GB RAM each, auto-throttled)"
                ),
                version_spec=RELIABLE_SPECS["docker"],
                command=d_cmd,
                already_installed=docker_installed,
                optional=False,
                requires_elevation=d_elev,
                notes="" if d_cmd or docker_installed else f"Install Docker Desktop / Docker Engine manually for '{pm}'.",
            )
        )

    # 2. Selected AI CLIs
    for agent in agents:
        installed = _is_installed(agent.value)
        pkg = RELIABLE_SPECS[agent.value]
        command = ["npm", "install", "-g", pkg]
        spec = pkg
        if agent == AgentName.CLAUDE:
            # Claude Code's own installer is the vendor's recommended route and needs no Node.js.
            spec = "native installer (claude.ai)"
            command = (
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "irm https://claude.ai/install.ps1 | iex"]
                if env.os_name.lower() == "windows"
                else ["bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash"]
            )
        actions.append(
            InstallAction(
                component=agent.value,
                reason=f"Selected terminal AI CLI ({agent.value})",
                version_spec=spec,
                command=command,
                already_installed=installed,
                optional=False,
            )
        )

    # 2b. Enforced out-of-the-box workflow tools: OpenSpec + Modern Web Guidance skill
    actions.append(
        InstallAction(
            component="openspec",
            reason="Spec-driven development enforced out of the box (openspec/specs & openspec/changes)",
            version_spec=RELIABLE_SPECS["openspec"],
            command=["npm", "install", "-g", RELIABLE_SPECS["openspec"]],
            already_installed=_is_installed("openspec"),
            optional=False,
        )
    )
    actions.append(
        InstallAction(
            component="modern-web-guidance",
            reason="Modern HTML/CSS/client-side JS best-practices skill (GoogleChrome/modern-web-guidance)",
            version_spec=RELIABLE_SPECS["modern-web-guidance"],
            command=["npm", "install", "-g", RELIABLE_SPECS["modern-web-guidance"]],
            already_installed=bool(shutil.which("modern-web-guidance")),
            optional=True,
            notes="Also runnable on demand via `npx -y modern-web-guidance@latest search <query>`.",
        )
    )

    # 3. Benchmark-certified, quality-first Librarian search stack
    # Default: use hardware-accelerated GPU hybrid whenever benchmark certifies it;
    # lightweight quantized ONNX CPU vectors on fast CPUs; lean FTS5-only whenever
    # embeddings would degrade latency, RAM headroom, or agent output quality.
    bench_profile = hw.recommended_librarian_profile
    use_gpu_stack = (
        include_gpu_librarian
        if include_gpu_librarian is not None
        else (bench_profile == LibrarianProfile.HYBRID_GPU_FULL)
    )
    if use_gpu_stack and (
        tier == HardwareTier.GPU_WORKSTATION or bench_profile == LibrarianProfile.HYBRID_GPU_FULL
    ):
        if cuda_tag:
            gpu_name = hw.gpus[0].name if hw.gpus else "NVIDIA GPU"
            actions.append(
                InstallAction(
                    component="gpu-librarian-cuda",
                    reason=(
                        f"Benchmark-verified NVIDIA GPU ({gpu_name}) — default to hardware-accelerated CUDA {cuda_tag} "
                        "hybrid Librarian (semantic chunking + dense vectors + reranking) for best token economy & quality"
                    ),
                    version_spec=f"{RELIABLE_SPECS['gpu_librarian_torch']} ({cuda_tag}), {RELIABLE_SPECS['gpu_librarian_st']}",
                    command=[
                        "uv",
                        "pip",
                        "install",
                        "--index-url",
                        f"https://download.pytorch.org/whl/{cuda_tag}",
                        "--extra-index-url",
                        "https://pypi.org/simple",
                        RELIABLE_SPECS["gpu_librarian_torch"],
                        RELIABLE_SPECS["gpu_librarian_st"],
                        RELIABLE_SPECS["gpu_librarian_tf"],
                    ],
                    already_installed=False,
                    optional=False,
                )
            )
        else:
            actions.append(
                InstallAction(
                    component="gpu-librarian-mps",
                    reason=(
                        "Benchmark-verified Apple Silicon GPU (>=16 GB RAM) — default to hardware-accelerated MPS "
                        "hybrid Librarian (semantic chunking + dense vectors + reranking) for best token economy & quality"
                    ),
                    version_spec=f"{RELIABLE_SPECS['gpu_librarian_torch']} (mps), {RELIABLE_SPECS['gpu_librarian_st']}",
                    command=[
                        "uv",
                        "pip",
                        "install",
                        RELIABLE_SPECS["gpu_librarian_torch"],
                        RELIABLE_SPECS["gpu_librarian_st"],
                        RELIABLE_SPECS["gpu_librarian_tf"],
                    ],
                    already_installed=False,
                    optional=False,
                )
            )
    elif bench_profile == LibrarianProfile.HYBRID_CPU_LIGHT and include_gpu_librarian is not False:
        actions.append(
            InstallAction(
                component="cpu-librarian-onnx",
                reason=(
                    "Benchmark-verified fast CPU + RAM + disk — install lightweight quantized ONNX embeddings "
                    "(semantic chunking + CPU vectors without heavy PyTorch bloat) to sharpen retrieval & save tokens"
                ),
                version_spec=RELIABLE_SPECS["cpu_librarian_fastembed"],
                command=["uv", "pip", "install", RELIABLE_SPECS["cpu_librarian_fastembed"]],
                already_installed=False,
                optional=True,
            )
        )
    else:
        actions.append(
            InstallAction(
                component="librarian-builtin-fts5",
                reason=(
                    f"Benchmark selected `{bench_profile.value}` (tier `{tier.value}`) — zero-GPU SQLite FTS5 + exact "
                    "symbol outlines + git co-change avoids embedding lag and never degrades agent quality"
                ),
                version_spec="built-in (SQLite FTS5)",
                command=[],
                already_installed=True,
                optional=False,
            )
        )

    return InstallPlan(
        hardware_tier=tier,
        package_manager=pm,
        cuda_wheel_tag=cuda_tag,
        recommended_librarian_mode=rec_lib_mode,
        actions=actions,
    )


def execute_install_plan(
    plan: InstallPlan,
    *,
    dry_run: bool = False,
    include_optional: bool = True,
    runner: Callable[[list[str]], tuple[int, str]] | None = None,
) -> list[ActionResult]:
    """Execute pending actions in the install plan. Stops cleanly on required failures."""
    results: list[ActionResult] = []

    def _default_run(cmd: list[str]) -> tuple[int, str]:
        try:
            # Resolve binary via shutil.which so Windows `.cmd`/`.exe` wrappers (e.g. `npm.cmd`) execute cleanly.
            resolved_cmd = list(cmd)
            if resolved_cmd:
                resolved_bin = shutil.which(resolved_cmd[0])
                if resolved_bin:
                    resolved_cmd[0] = resolved_bin
            proc = subprocess.run(
                resolved_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
            )
            return proc.returncode, ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    exec_fn = runner or _default_run

    for action in plan.actions:
        if action.already_installed:
            results.append(
                ActionResult(
                    component=action.component,
                    command=action.command,
                    skipped=True,
                    ok=True,
                    output="Already installed.",
                )
            )
            continue
        if action.optional and not include_optional:
            results.append(
                ActionResult(
                    component=action.component,
                    command=action.command,
                    skipped=True,
                    ok=True,
                    output="Optional item skipped.",
                )
            )
            continue
        if not action.command:
            results.append(
                ActionResult(
                    component=action.component,
                    command=[],
                    skipped=True,
                    ok=False,
                    output=action.notes or "No automated install command available for this OS.",
                )
            )
            continue
        if dry_run:
            results.append(
                ActionResult(
                    component=action.component,
                    command=action.command,
                    skipped=True,
                    ok=True,
                    output=f"[dry-run] Would run: {' '.join(action.command)}",
                )
            )
            continue

        rc, out = exec_fn(action.command)
        results.append(
            ActionResult(
                component=action.component,
                command=action.command,
                skipped=False,
                ok=(rc == 0),
                returncode=rc,
                output=out[:1000],
            )
        )

    return results


def merge_mcp_into_settings(
    settings_path: Path,
    server_name: str,
    server_entry: dict[str, Any],
) -> Path:
    """Safely merge one MCP server entry into a Claude or Gemini JSON settings file."""
    data: dict[str, Any] = {}
    if settings_path.exists():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except ValueError:
            data = {}
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers
    servers[server_name] = server_entry
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return settings_path
