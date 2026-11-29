"""Fast offline tests for the Swiss-clock Hardware & Librarian Feasibility Benchmark."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from typer.testing import CliRunner

from vanilla.benchmark import run_librarian_benchmark, select_optimal_librarian_profile
from vanilla.cli import app
from vanilla.config import (
    EnvironmentProfile,
    GpuInfo,
    HardwareProfile,
    LibrarianProfile,
    ProjectConfig,
    VanillaConfig,
    save_config,
)
from vanilla.discovery import discover_hardware
from vanilla.installer import build_install_plan
from vanilla.mcp_server import build_mcp_server


def test_benchmark_selects_hybrid_gpu_full_by_default_on_verified_gpu():
    hw = HardwareProfile(
        cpu_model="Workstation CPU",
        cpu_physical_cores=12,
        cpu_logical_cores=24,
        ram_total_gb=64.0,
        gpus=[GpuInfo(name="RTX 4080", vendor="NVIDIA", vram_mb=16384, driver="560.35")],
        recommended_librarian_device="cuda",
    )
    res = select_optimal_librarian_profile(
        hw,
        fts5_index_ms=4.2,
        fts5_query_ms=0.4,
        vector_backend="torch-cuda",
        vector_rank_ms=1.8,
        vectors_per_sec=1_100_000,
        disk_io_mb_s=450.0,
    )
    assert res.recommended_profile == LibrarianProfile.HYBRID_GPU_FULL
    assert res.gpu_accelerated is True
    assert res.semantic_chunking_feasible is True
    assert res.dense_vectors_feasible is True

    # Installer defaults to hardware-accelerated CUDA Librarian when benchmark certifies HYBRID_GPU_FULL
    hw.recommended_librarian_profile = res.recommended_profile
    plan = build_install_plan(EnvironmentProfile(os_name="Linux"), hw)
    comps = [a.component for a in plan.actions]
    assert "gpu-librarian-cuda" in comps


def test_benchmark_selects_hybrid_cpu_light_on_fast_cpu_without_gpu():
    hw = HardwareProfile(
        cpu_model="Fast Laptop CPU",
        cpu_physical_cores=8,
        cpu_logical_cores=16,
        ram_total_gb=16.0,
        gpus=[],
        recommended_librarian_device="cpu",
    )
    res = select_optimal_librarian_profile(
        hw,
        fts5_index_ms=6.5,
        fts5_query_ms=0.7,
        vector_backend="numpy-cpu",
        vector_rank_ms=12.0,
        vectors_per_sec=160_000,
        disk_io_mb_s=320.0,
    )
    assert res.recommended_profile == LibrarianProfile.HYBRID_CPU_LIGHT
    assert res.gpu_accelerated is False
    assert res.semantic_chunking_feasible is True
    assert res.dense_vectors_feasible is True

    hw.recommended_librarian_profile = res.recommended_profile
    plan = build_install_plan(EnvironmentProfile(os_name="Linux"), hw)
    comps = [a.component for a in plan.actions]
    assert "cpu-librarian-onnx" in comps


def test_benchmark_refuses_vectors_when_hardware_would_degrade_quality():
    # Even with an NVIDIA GPU, if disk I/O or RAM fails Swiss-clock gates, refuse vector bloat
    weak_hw = HardwareProfile(
        cpu_model="Old Dual-Core",
        cpu_physical_cores=2,
        cpu_logical_cores=4,
        ram_total_gb=8.0,
        gpus=[],
        recommended_librarian_device="cpu",
    )
    res = select_optimal_librarian_profile(
        weak_hw,
        fts5_index_ms=25.0,
        fts5_query_ms=2.1,
        vector_backend="python-cpu",
        vector_rank_ms=420.0,
        vectors_per_sec=4_500,
        disk_io_mb_s=28.0,
    )
    assert res.recommended_profile == LibrarianProfile.FTS5_SYMBOL_EXACT
    assert res.semantic_chunking_feasible is False
    assert res.dense_vectors_feasible is False
    assert "NEVER" in res.rationale

    weak_hw.recommended_librarian_profile = res.recommended_profile
    plan = build_install_plan(EnvironmentProfile(os_name="Linux"), weak_hw)
    comps = [a.component for a in plan.actions]
    assert "librarian-builtin-fts5" in comps
    assert "gpu-librarian-cuda" not in comps
    assert "cpu-librarian-onnx" not in comps


def test_live_micro_benchmark_cli_and_mcp(tmp_path: Path, monkeypatch):
    home = tmp_path / "bench-home"
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    save_config(cfg, home=home)

    hw = discover_hardware(tmp_path, run_benchmark=True)
    assert hw.benchmark is not None
    assert hw.benchmark.fts5_index_ms > 0
    assert hw.benchmark.disk_io_mb_s > 0
    assert hw.benchmark.vectors_per_sec > 0
    assert hw.recommended_librarian_profile == hw.benchmark.recommended_profile

    # Standalone call works directly too
    direct = run_librarian_benchmark(hw, work_anchor=tmp_path)
    assert direct.measured_at

    # CLI `vanilla benchmark --json --save`
    monkeypatch.setenv("VANILLA_HOME", str(home))
    runner = CliRunner()
    res = runner.invoke(app, ["benchmark", "--json", "--save"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["recommended_profile"] in {p.value for p in LibrarianProfile}

    # MCP `hardware_benchmark`
    mcp = build_mcp_server(cfg=cfg, home=home)

    async def _run():
        tools = {t.name for t in await mcp.list_tools()}
        assert "hardware_benchmark" in tools
        _, out = await mcp.call_tool("hardware_benchmark", {})
        mdata = json.loads(out["result"])
        assert mdata["recommended_profile"] in {p.value for p in LibrarianProfile}

    asyncio.run(_run())
