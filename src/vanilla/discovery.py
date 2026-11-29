"""Full environment, hardware, and repository discovery (read-only, cross-platform)."""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from vanilla.agents.registry import detect_installed_agents
from vanilla.config import (
    EnvironmentProfile,
    GpuInfo,
    HardwareProfile,
    ProjectType,
    ToolAvailability,
)

CODE_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".cs", ".cpp", ".cc", ".c", ".h", ".hpp",
    ".rb", ".php", ".swift", ".scala", ".sql", ".sh", ".ps1",
}
SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".next",
    "dist", "build", "target", ".tox", ".pytest_cache", ".mypy_cache",
}


def _run_text(cmd: list[str], cwd: Path | None = None, timeout: int = 10) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip()


def _detect_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    proc_ver = Path("/proc/version")
    if proc_ver.exists():
        try:
            text = proc_ver.read_text(encoding="utf-8", errors="replace").lower()
            return "microsoft" in text or "wsl" in text
        except OSError:
            return False
    return False


def _probe_tool(name: str, version_flag: str = "--version") -> ToolAvailability:
    found = shutil.which(name)
    if not found:
        return ToolAvailability(installed=False)
    ver = _run_text([found, version_flag], timeout=8)
    first_line = ver.splitlines()[0].strip() if ver else None
    return ToolAvailability(installed=True, path=found, version=first_line)


def discover_environment() -> EnvironmentProfile:
    """Inspect OS, shell, Python runtime, developer CLIs, and AI CLIs."""
    tools: dict[str, ToolAvailability] = {}

    for agent_name, avail in detect_installed_agents().items():
        tools[agent_name.value] = avail

    for cli_name in ("git", "gh", "docker", "uv", "node", "npm", "openspec"):
        tools[cli_name] = _probe_tool(cli_name)

    shell = (
        os.environ.get("SHELL")
        or os.environ.get("ComSpec")
        or ("powershell" if platform.system() == "Windows" else "unknown")
    )

    return EnvironmentProfile(
        os_name=platform.system(),
        os_release=platform.release(),
        is_wsl=_detect_wsl(),
        hostname=socket.gethostname(),
        shell=shell,
        python_version=platform.python_version(),
        tools=tools,
    )


def _detect_cpu_model() -> str:
    system = platform.system()
    if system == "Linux":
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.exists():
            try:
                for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.lower().startswith("model name"):
                        _, _, val = line.partition(":")
                        if val.strip():
                            return val.strip()
            except OSError:
                pass
    elif system == "Darwin":
        brand = _run_text(["sysctl", "-n", "machdep.cpu.brand_string"])
        if brand:
            return brand
    elif system == "Windows":
        out = _run_text(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name"],
            timeout=10,
        )
        if out:
            return out.splitlines()[0].strip()
    return platform.processor() or platform.machine() or "unknown"


def _detect_gpus() -> list[GpuInfo]:
    gpus: list[GpuInfo] = []

    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        out = _run_text(
            [
                nvidia_smi,
                "--query-gpu=name,memory.total,driver_version,power.limit",
                "--format=csv,noheader,nounits",
            ],
            timeout=10,
        )
        if out:
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 2:
                    continue
                vram = None
                try:
                    vram = int(float(parts[1]))
                except ValueError:
                    pass
                driver = parts[2] if len(parts) > 2 and parts[2] not in ("", "[N/A]") else None
                power = None
                if len(parts) > 3:
                    try:
                        power = round(float(parts[3]), 1)
                    except ValueError:
                        pass
                gpus.append(
                    GpuInfo(
                        name=parts[0],
                        vendor="NVIDIA",
                        vram_mb=vram,
                        driver=driver,
                        power_limit_w=power,
                    )
                )

    if not gpus and platform.system() == "Darwin" and platform.machine() == "arm64":
        gpus.append(GpuInfo(name="Apple Silicon Integrated GPU (MPS)", vendor="Apple"))

    if not gpus and shutil.which("rocm-smi"):
        out = _run_text(["rocm-smi", "--showproductname"], timeout=10)
        if out:
            m = re.search(r"Card series:\s*(.+)", out)
            gpus.append(GpuInfo(name=m.group(1).strip() if m else "AMD ROCm GPU", vendor="AMD"))

    return gpus


def compute_hardware_recommendations(
    physical_cores: int,
    logical_cores: int,
    ram_total_gb: float,
    gpus: list[GpuInfo],
) -> tuple[int, int, str]:
    """Derive safe lane concurrency, per-lane test workers, and Librarian compute device."""
    # Reserve ~8 GB for OS/Docker/IDE, then ~8 GB per concurrent build lane; cap at 4.
    by_ram = max(1, int((ram_total_gb - 6.0) // 8.0)) if ram_total_gb > 0 else 1
    by_cpu = max(1, physical_cores // 4)
    max_lanes = max(1, min(4, by_ram, by_cpu))

    # Avoid oversubscribing CPU when lanes run test suites simultaneously.
    test_workers = max(1, min(8, logical_cores // max_lanes))

    device = "cpu"
    for g in gpus:
        if g.vendor == "NVIDIA" and (g.vram_mb is None or g.vram_mb >= 4096):
            device = "cuda"
            break
        if g.vendor == "Apple":
            device = "mps"
            break

    return max_lanes, test_workers, device


def discover_hardware(
    target_path: Path | None = None,
    *,
    run_benchmark: bool = True,
) -> HardwareProfile:
    """Perform full read-only hardware discovery (CPU, GPU, RAM, Disk), sizing, and Librarian benchmark."""
    from vanilla.benchmark import run_librarian_benchmark

    cpu_model = _detect_cpu_model()
    physical = psutil.cpu_count(logical=False) or 1
    logical = psutil.cpu_count(logical=True) or physical
    vm = psutil.virtual_memory()
    ram_total_gb = round(vm.total / (1024**3), 1)
    ram_avail_gb = round(vm.available / (1024**3), 1)

    disk_anchor = target_path if (target_path and target_path.exists()) else Path.home()
    du = shutil.disk_usage(str(disk_anchor))
    disk_total_gb = round(du.total / (1024**3), 1)
    disk_free_gb = round(du.free / (1024**3), 1)

    gpus = _detect_gpus()
    max_lanes, test_workers, device = compute_hardware_recommendations(
        physical, logical, ram_total_gb, gpus
    )

    hw = HardwareProfile(
        cpu_model=cpu_model,
        cpu_physical_cores=physical,
        cpu_logical_cores=logical,
        ram_total_gb=ram_total_gb,
        ram_available_gb=ram_avail_gb,
        disk_total_gb=disk_total_gb,
        disk_free_gb=disk_free_gb,
        gpus=gpus,
        recommended_max_lanes=max_lanes,
        recommended_test_workers=test_workers,
        recommended_librarian_device=device,  # type: ignore[arg-type]
    )
    if run_benchmark:
        from vanilla.config import vanilla_home

        lib_anchor = vanilla_home()
        lib_anchor.mkdir(parents=True, exist_ok=True)
        bench = run_librarian_benchmark(hw, work_anchor=lib_anchor)
        hw.benchmark = bench
        hw.recommended_librarian_profile = bench.recommended_profile
    return hw


@dataclass
class RepoInspection:
    path: Path
    exists: bool
    is_git_repo: bool = False
    remote: str = ""
    current_branch: str = "main"
    commit_count: int = 0
    recent_commits_28d: int = 0
    release_tags: int = 0
    code_files: int = 0
    code_lines: int = 0
    stack: list[str] = field(default_factory=list)
    suggested_type: ProjectType = ProjectType.GREENFIELD
    suggestion_reason: str = ""


def inspect_repository(path: Path) -> RepoInspection:
    """Inspect a local project folder to detect stack, git maturity, and recommended posture."""
    resolved = path.expanduser().resolve()
    info = RepoInspection(path=resolved, exists=resolved.exists())
    if not resolved.exists() or not resolved.is_dir():
        info.suggestion_reason = "Folder does not exist yet — treating as greenfield."
        return info

    # Detect tech stack markers
    stack: list[str] = []
    markers = [
        ("pyproject.toml", "python"),
        ("requirements.txt", "python"),
        ("package.json", "node/ts"),
        ("tsconfig.json", "typescript"),
        ("Cargo.toml", "rust"),
        ("go.mod", "go"),
        ("docker-compose.yml", "docker"),
        ("Dockerfile", "docker"),
        ("openspec", "openspec"),
    ]
    for marker, label in markers:
        if (resolved / marker).exists() and label not in stack:
            stack.append(label)
    if list(resolved.glob("**/*.tf"))[:1]:
        stack.append("terraform")
    info.stack = stack

    # Count code files & lines (capped fast walk for responsiveness)
    files = 0
    lines = 0
    for root, dirs, filenames in os.walk(resolved):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in filenames:
            p = Path(root) / fname
            if p.suffix.lower() not in CODE_EXTENSIONS:
                continue
            files += 1
            try:
                if p.stat().st_size <= 512_000:
                    with p.open("rb") as fh:
                        lines += fh.read().count(b"\n") + 1
            except OSError:
                continue
            if files >= 4000:
                break
        if files >= 4000:
            break
    info.code_files = files
    info.code_lines = lines

    # Git signals
    if (resolved / ".git").exists() or _run_text(["git", "rev-parse", "--is-inside-work-tree"], cwd=resolved) == "true":
        info.is_git_repo = True
        info.remote = _run_text(["git", "remote", "get-url", "origin"], cwd=resolved) or ""
        info.current_branch = _run_text(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=resolved) or "main"
        c_total = _run_text(["git", "rev-list", "--count", "HEAD"], cwd=resolved)
        if c_total and c_total.isdigit():
            info.commit_count = int(c_total)
        c_recent = _run_text(["git", "rev-list", "--count", "--since=28 days ago", "HEAD"], cwd=resolved)
        if c_recent and c_recent.isdigit():
            info.recent_commits_28d = int(c_recent)
        tags = _run_text(["git", "tag", "-l", "v*"], cwd=resolved)
        if tags:
            info.release_tags = len([t for t in tags.splitlines() if t.strip()])

    # Suggest project type from measured facts
    if info.code_lines < 10_000 and info.commit_count < 30:
        info.suggested_type = ProjectType.GREENFIELD
        info.suggestion_reason = (
            f"{info.code_lines:,} code lines and {info.commit_count} commits — small/early project; direct file reads are fastest."
        )
    elif info.release_tags >= 1 and info.recent_commits_28d < 20:
        info.suggested_type = ProjectType.MATURE
        info.suggestion_reason = (
            f"{info.release_tags} release tags and {info.recent_commits_28d} commits in the last 28 days — stable production repo."
        )
    elif info.code_lines >= 25_000 and info.recent_commits_28d >= 20:
        info.suggested_type = ProjectType.GROWTH
        info.suggestion_reason = (
            f"{info.code_lines:,} code lines and {info.recent_commits_28d} commits in 28 days — active, fast-growing repo."
        )
    else:
        info.suggested_type = ProjectType.BROWNFIELD
        info.suggestion_reason = (
            f"{info.code_lines:,} code lines across {info.code_files:,} files with {info.commit_count} commits — existing codebase needing caller & history checks."
        )

    return info
