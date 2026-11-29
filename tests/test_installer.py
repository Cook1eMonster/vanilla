"""Offline unit tests for hardware- and OS-matched software provisioning."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import (
    AgentName,
    EnvironmentProfile,
    GpuInfo,
    HardwareProfile,
    ToolAvailability,
)
from vanilla.installer import (
    HardwareTier,
    build_install_plan,
    choose_hardware_tier,
    detect_cuda_wheel_tag,
    execute_install_plan,
    merge_mcp_into_settings,
)

runner = CliRunner()


def test_hardware_tier_and_cuda_wheel_selection() -> None:
    light = HardwareProfile(cpu_physical_cores=2, cpu_logical_cores=4, ram_total_gb=8.0, gpus=[])
    assert choose_hardware_tier(light) == HardwareTier.LIGHT_LAPTOP

    mid = HardwareProfile(cpu_physical_cores=6, cpu_logical_cores=12, ram_total_gb=16.0, gpus=[])
    assert choose_hardware_tier(mid) == HardwareTier.MID_MACHINE

    gpu_ws = HardwareProfile(
        cpu_physical_cores=12,
        cpu_logical_cores=24,
        ram_total_gb=32.0,
        gpus=[GpuInfo(name="RTX 4090", vendor="NVIDIA", vram_mb=24576, driver="560.35.03")],
    )
    assert choose_hardware_tier(gpu_ws) == HardwareTier.GPU_WORKSTATION
    assert detect_cuda_wheel_tag(gpu_ws) == "cu124"

    older_gpu = HardwareProfile(
        gpus=[GpuInfo(name="RTX 3080", vendor="NVIDIA", vram_mb=10240, driver="535.129")]
    )
    assert detect_cuda_wheel_tag(older_gpu) == "cu121"


def test_build_and_execute_install_plan_with_mock_runner() -> None:
    env = EnvironmentProfile(
        os_name="Windows",
        tools={
            "git": ToolAvailability(installed=True, path="C:/git.exe"),
            "uv": ToolAvailability(installed=True, path="C:/uv.exe"),
            "gh": ToolAvailability(installed=False),
            "node": ToolAvailability(installed=True, path="C:/node.exe"),
            "claude": ToolAvailability(installed=True, path="C:/claude.exe"),
            "gemini": ToolAvailability(installed=False),
        },
    )
    hw = HardwareProfile(
        cpu_physical_cores=12,
        cpu_logical_cores=24,
        ram_total_gb=32.0,
        gpus=[GpuInfo(name="RTX 4090", vendor="NVIDIA", vram_mb=24576, driver="560.1")],
    )

    plan = build_install_plan(
        env,
        hw,
        desired_agents=[AgentName.CLAUDE, AgentName.GEMINI],
        include_gpu_librarian=True,
        package_manager_override="winget",
    )
    assert plan.hardware_tier == HardwareTier.GPU_WORKSTATION
    assert plan.cuda_wheel_tag == "cu124"
    pending_names = [a.component for a in plan.pending_actions]
    assert "gemini" in pending_names
    assert "gh" in pending_names
    assert "openspec" in pending_names
    assert "gpu-librarian-cuda" in pending_names
    assert "claude" not in pending_names  # already installed

    # Execute with fake runner (zero real installs!)
    executed: list[list[str]] = []

    def _fake_runner(cmd: list[str]) -> tuple[int, str]:
        executed.append(cmd)
        return 0, "ok"

    results = execute_install_plan(plan, dry_run=False, runner=_fake_runner)
    assert all(r.ok for r in results)
    assert len(executed) == len(pending_names)
    assert any("@google/gemini-cli@latest" in " ".join(c) for c in executed)
    assert any("@fission-ai/openspec@latest" in " ".join(c) for c in executed)
    assert any("cu124" in " ".join(c) for c in executed)


def test_merge_mcp_preserves_existing_servers(tmp_path: Path) -> None:
    cfg_file = tmp_path / "settings.json"
    cfg_file.write_text(
        json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "echo"}}}),
        encoding="utf-8",
    )
    merge_mcp_into_settings(cfg_file, "vanilla", {"command": "vanilla", "args": ["mcp", "serve"]})
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert "other" in data["mcpServers"]
    assert "vanilla" in data["mcpServers"]


def test_cli_setup_preview() -> None:
    res = runner.invoke(app, ["setup", "--agents", "claude,gemini"])
    assert res.exit_code == 0, res.output
    assert "Vanilla Hardware-Matched Setup" in res.output
