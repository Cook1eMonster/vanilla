"""Fast offline tests for Vanilla Resource Monitor, Auto-Throttle (Gaming Mode) & Diagnostics."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import (
    LaneConfig,
    ProjectConfig,
    ResourceGuardConfig,
    VanillaConfig,
    save_config,
)
from vanilla.lanes import run_lane
from vanilla.mcp_server import build_mcp_server
from vanilla.resource_monitor import (
    GpuLiveStats,
    ProcessEntry,
    ResourceSnapshot,
    diagnose_system_issues,
    evaluate_throttle,
    set_manual_pause,
)


def _base_snap(**overrides) -> ResourceSnapshot:
    defaults = dict(
        sampled_at="2026-11-29T13:45:00+01:00",
        cpu_pct=18.0,
        ram_total_gb=32.0,
        ram_available_gb=20.0,
        ram_used_pct=37.5,
        swap_used_pct=5.0,
        disk_free_gb=180.0,
        gpus=[
            GpuLiveStats(
                name="NVIDIA RTX 3080",
                utilization_pct=4.0,
                vram_used_mb=900,
                vram_total_mb=12288,
                vram_used_pct=7.3,
                temperature_c=46,
                power_w=28.0,
            )
        ],
    )
    defaults.update(overrides)
    return ResourceSnapshot(**defaults)


def test_throttle_full_speed_throttled_and_gaming_standstill():
    guard = ResourceGuardConfig()

    # 1. Idle workstation -> full speed & GPU Librarian allowed
    full = evaluate_throttle(_base_snap(), guard, base_workers=6)
    assert full.state == "full_speed"
    assert full.recommended_workers == 6
    assert full.allow_gpu_librarian is True
    assert full.low_priority is False

    # 2. Elevated CPU (80%) -> throttled (halves workers, yields GPU)
    th = evaluate_throttle(_base_snap(cpu_pct=80.0), guard, base_workers=6)
    assert th.state == "throttled"
    assert th.recommended_workers == 3
    assert th.allow_gpu_librarian is False
    assert th.low_priority is True

    # 3. Game launched -> instant STANDSTILL (0 workers, GPU yielded)
    game = evaluate_throttle(_base_snap(detected_foreground_apps=["eldenring.exe"]), guard, base_workers=6)
    assert game.state == "standstill"
    assert game.recommended_workers == 0
    assert game.allow_gpu_librarian is False

    # 4. High GPU util (75% gaming/rendering) -> instant STANDSTILL even for unlisted game
    gpu_busy = evaluate_throttle(
        _base_snap(
            gpus=[
                GpuLiveStats(
                    name="RTX 3080",
                    utilization_pct=75.0,
                    vram_used_mb=6200,
                    vram_total_mb=12288,
                    vram_used_pct=50.5,
                    temperature_c=71,
                )
            ]
        ),
        guard,
        base_workers=6,
    )
    assert gpu_busy.state == "standstill"
    assert gpu_busy.allow_gpu_librarian is False

    # 5. Low free RAM on 32 GB desktop (< 4 GB floor) -> STANDSTILL
    low_ram = evaluate_throttle(_base_snap(ram_available_gb=2.1), guard, base_workers=6)
    assert low_ram.state == "standstill"

    # 5b. 8 GB MacBook / light laptop with 2.2 GB free (> 15% = 1.2 GB adaptive floor) -> MUST NOT deadlock!
    macbook_8gb = evaluate_throttle(_base_snap(ram_total_gb=8.0, ram_available_gb=2.2, gpus=[]), guard, base_workers=2)
    assert macbook_8gb.state == "full_speed"

    # 6. Manual pause -> STANDSTILL
    manual = evaluate_throttle(_base_snap(manual_pause_active=True), guard, base_workers=6)
    assert manual.state == "standstill"


def test_exact_process_matching_never_false_triggers_on_systemd_resolved():
    from vanilla.resource_monitor import sample_system_resources

    guard = ResourceGuardConfig()
    snap = sample_system_resources(guard)
    # Core Linux daemon `systemd-resolved` must NEVER match DaVinci `resolve`
    assert not any("systemd-resolved" in a.lower() for a in snap.detected_foreground_apps)


def test_diagnostics_flags_runaway_cpu_memory_thermal_disk_and_zombies():
    guard = ResourceGuardConfig()
    snap = _base_snap(
        ram_available_gb=2.0,
        ram_used_pct=93.8,
        swap_used_pct=72.0,
        disk_free_gb=6.5,
        zombie_count=7,
        gpus=[
            GpuLiveStats(
                name="RTX 3080",
                utilization_pct=95.0,
                vram_used_mb=11000,
                vram_total_mb=12288,
                vram_used_pct=89.5,
                temperature_c=88,
            )
        ],
        top_cpu_processes=[ProcessEntry(pid=4242, name="stuck-worker", cpu_pct=96.0, ram_mb=1800.0, status="running")],
        top_ram_processes=[ProcessEntry(pid=9999, name="chrome", cpu_pct=12.0, ram_mb=9500.0, status="sleeping")],
        detected_foreground_apps=["cyberpunk2077.exe"],
    )
    issues = diagnose_system_issues(snap, guard)
    cats = {i.category for i in issues}
    assert {"memory", "cpu", "gpu", "disk", "processes", "gaming-mode"}.issubset(cats)


def test_lane_honors_manual_standstill_pause_and_cli_mcp(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_WSL_TASKLIST", "1")
    home = tmp_path / "vhome"
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "build-queue.md").write_text("- [ ] 1.1 | build | default | Build feature\n", encoding="utf-8")

    cfg = VanillaConfig(
        project=ProjectConfig(name="app", path=str(repo)),
        lanes=[LaneConfig(name="primary", folder=str(repo), queue_file="build-queue.md")],
    )
    save_config(cfg, home=home)

    # Enable manual Gaming Mode pause -> `run_lane(..., dry_run=True)` reports STANDSTILL instead of launching
    set_manual_pause(True, home=home)
    logs: list[str] = []
    rc = run_lane(cfg, "primary", dry_run=True, home=home, log_fn=logs.append)
    assert rc == 0
    assert any("STANDSTILL" in ln for ln in logs)

    # CLI commands (`vanilla top --json`, `vanilla resources pause/resume/diagnose`)
    monkeypatch.setenv("VANILLA_HOME", str(home))
    runner = CliRunner()
    top_res = runner.invoke(app, ["top", "--json"])
    assert top_res.exit_code == 0, top_res.output
    parsed = json.loads(top_res.output)
    assert parsed["throttle"]["state"] == "standstill"

    res_resume = runner.invoke(app, ["resources", "resume"])
    assert res_resume.exit_code == 0
    assert "cleared" in res_resume.output.lower()

    res_diag = runner.invoke(app, ["resources", "diagnose"])
    assert res_diag.exit_code == 0

    # MCP tools `system_resources` & `system_diagnose`
    mcp = build_mcp_server(cfg=cfg, home=home)

    async def _run():
        tools = {t.name for t in await mcp.list_tools()}
        assert "system_resources" in tools
        assert "system_diagnose" in tools
        _, out = await mcp.call_tool("system_resources", {})
        data = json.loads(out["result"])
        assert "throttle" in data and "snapshot" in data and "diagnostics" in data

        _, dout = await mcp.call_tool("system_diagnose", {})
        assert isinstance(json.loads(dout["result"]), list)

    asyncio.run(_run())
