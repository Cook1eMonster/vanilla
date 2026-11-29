"""Tests for hardware, environment, and repository discovery."""

from __future__ import annotations

from pathlib import Path

from vanilla.config import GpuInfo, ProjectType
from vanilla.discovery import (
    compute_hardware_recommendations,
    discover_environment,
    discover_hardware,
    inspect_repository,
)


def test_hardware_recommendations_scale_with_machine() -> None:
    # Small laptop: 4 cores, 8 logical, 16 GB RAM, no GPU
    lanes, workers, dev = compute_hardware_recommendations(4, 8, 16.0, [])
    assert lanes == 1
    assert workers == 8
    assert dev == "cpu"

    # Workstation: 16 physical / 32 logical, 64 GB RAM, 24 GB NVIDIA GPU
    lanes, workers, dev = compute_hardware_recommendations(
        16, 32, 64.0, [GpuInfo(name="RTX 4090", vendor="NVIDIA", vram_mb=24576)]
    )
    assert lanes == 4
    assert workers == 8
    assert dev == "cuda"

    # Apple Silicon Mac
    lanes, workers, dev = compute_hardware_recommendations(
        10, 10, 32.0, [GpuInfo(name="Apple Silicon", vendor="Apple")]
    )
    assert lanes == 2
    assert dev == "mps"


def test_live_environment_and_hardware_discovery() -> None:
    env = discover_environment()
    assert env.os_name
    assert env.python_version
    assert "claude" in env.tools and "gemini" in env.tools

    hw = discover_hardware()
    assert hw.cpu_logical_cores >= 1
    assert hw.ram_total_gb > 0
    assert hw.disk_total_gb > 0
    assert hw.recommended_max_lanes >= 1


def test_inspect_greenfield_repository(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
    insp = inspect_repository(tmp_path)
    assert insp.exists
    assert "python" in insp.stack
    assert insp.code_files == 1
    assert insp.suggested_type == ProjectType.GREENFIELD
