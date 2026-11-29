"""Fast offline tests for Hardware-Sized Local Docker GitHub Actions Runners & Auto-Throttle Feedback Loop."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import (
    EnvironmentProfile,
    HardwareProfile,
    LocalRunnersConfig,
    ProjectConfig,
    ToolAvailability,
    VanillaConfig,
    save_config,
)
from vanilla.installer import build_install_plan
from vanilla.local_runners import (
    cheap_model_for,
    compute_optimal_runner_plan,
    render_hourly_runner_schedule,
    render_runners_compose_yaml,
    run_hourly_resource_check,
    sync_runners_with_throttle,
    write_runners_compose,
)
from vanilla.mcp_server import build_mcp_server
from vanilla.resource_monitor import ThrottleDecision
from vanilla.templates import render_github_ci_workflow


def test_runner_sizing_scales_with_hardware_and_protects_weak_laptops():
    # Weak 8 GB / 2-core laptop -> 0 local runners (never thrash the host)
    weak = HardwareProfile(cpu_physical_cores=2, cpu_logical_cores=4, ram_total_gb=8.0, disk_free_gb=100.0)
    p_weak = compute_optimal_runner_plan(weak)
    assert p_weak.feasible is False
    assert p_weak.recommended_count == 0

    # Low disk -> 0 local runners
    low_disk = HardwareProfile(cpu_physical_cores=8, cpu_logical_cores=16, ram_total_gb=32.0, disk_free_gb=12.0)
    assert compute_optimal_runner_plan(low_disk).feasible is False

    # 12-core / 32 GB workstation -> 3 runners @ 3.0 CPUs / 6.0 GB RAM
    workstation = HardwareProfile(cpu_physical_cores=12, cpu_logical_cores=24, ram_total_gb=32.0, disk_free_gb=400.0)
    p_ws = compute_optimal_runner_plan(workstation, docker_installed=True, docker_daemon_running=True)
    assert p_ws.feasible is True
    assert p_ws.recommended_count == 3
    assert p_ws.cpus_per_runner == 3.0
    assert p_ws.memory_gb_per_runner == 6.0


def test_installer_adds_docker_when_missing_on_feasible_host(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None if name == "docker" else f"/usr/bin/{name}")
    env = EnvironmentProfile(
        os_name="Linux",
        tools={"docker": ToolAvailability(installed=False)},
    )
    hw = HardwareProfile(cpu_physical_cores=8, cpu_logical_cores=16, ram_total_gb=32.0, disk_free_gb=200.0)
    plan = build_install_plan(env, hw, package_manager_override="apt-get")
    docker_actions = [a for a in plan.actions if a.component == "docker"]
    assert len(docker_actions) == 1
    assert docker_actions[0].already_installed is False
    assert "docker.io" in " ".join(docker_actions[0].command)


def test_compose_generation_and_self_hosted_ci_workflow(tmp_path: Path):
    cfg = VanillaConfig(
        project=ProjectConfig(name="demo", path=str(tmp_path), remote="https://github.com/org/demo.git", stack=["python"]),
        local_runners=LocalRunnersConfig(enabled=True, runner_count=2, cpus_per_runner=3.0, memory_gb_per_runner=6.0),
    )
    yml_text = render_runners_compose_yaml(cfg)
    parsed = yaml.safe_load(yml_text)
    assert set(parsed["services"].keys()) == {"vanilla-gha-runner-1", "vanilla-gha-runner-2"}
    svc1 = parsed["services"]["vanilla-gha-runner-1"]
    assert svc1["labels"]["vanilla.managed"] == "true"
    assert svc1["cpus"] == 3.0
    assert svc1["mem_limit"] == "6144m"
    assert svc1["environment"]["ACCESS_TOKEN"] == "${GITHUB_RUNNER_TOKEN}"  # never hardcoded!

    out = write_runners_compose(cfg, home=tmp_path)
    assert out.exists()

    ci_yml = render_github_ci_workflow(["python"], "main", self_hosted_labels=cfg.local_runners.labels)
    assert "runs-on: [self-hosted, vanilla-local]" in ci_yml


def test_closed_loop_feedback_pauses_throttles_and_unpauses_only_vanilla_containers():
    cfg = VanillaConfig(
        local_runners=LocalRunnersConfig(enabled=True, runner_count=2, cpus_per_runner=4.0, memory_gb_per_runner=6.0)
    )

    executed: list[list[str]] = []

    def _mock_docker_running(cmd: list[str]) -> tuple[int, str]:
        executed.append(cmd)
        if cmd[:2] == ["docker", "info"]:
            return 0, "27.0.3"
        if cmd[:2] == ["docker", "ps"]:
            # Strictly filtered by label=vanilla.managed=true
            assert "label=vanilla.managed=true" in cmd
            return 0, "vanilla-gha-runner-1\trunning\tUp 10 minutes\nvanilla-gha-runner-2\trunning\tUp 10 minutes"
        return 0, "ok"

    # 1. Gaming Mode STANDSTILL (default disable_on_standstill=True) -> docker stop frees 100% RAM/CPU/GPU
    standstill = ThrottleDecision(
        state="standstill", recommended_workers=0, allow_gpu_librarian=False, low_priority=True, reasons=["Game running"]
    )
    r_stop = sync_runners_with_throttle(cfg, standstill, runner_fn=_mock_docker_running)
    assert r_stop["docker_ready"] is True
    assert [a["action"] for a in r_stop["actions"]] == ["disable_stop", "disable_stop"]
    assert ["docker", "stop", "vanilla-gha-runner-1"] in executed
    assert ["docker", "stop", "vanilla-gha-runner-2"] in executed

    # 2. Elevated CPU THROTTLED -> keeps 1 runner at half CPUs (2) and disables excess runner #2
    executed.clear()
    throttled = ThrottleDecision(
        state="throttled", recommended_workers=2, allow_gpu_librarian=False, low_priority=True, reasons=["CPU 80%"]
    )
    r_th = sync_runners_with_throttle(cfg, throttled, runner_fn=_mock_docker_running)
    assert [a["action"] for a in r_th["actions"]] == ["throttle_cpus", "disable_excess"]
    assert ["docker", "update", "--cpus", "2", "vanilla-gha-runner-1"] in executed
    assert ["docker", "stop", "vanilla-gha-runner-2"] in executed

    # 3. PC Free FULL SPEED after gaming -> re-enables stopped runner (`docker start`) & unpauses paused runner + restores --cpus 4
    executed.clear()

    def _mock_docker_stopped_and_paused(cmd: list[str]) -> tuple[int, str]:
        executed.append(cmd)
        if cmd[:2] == ["docker", "info"]:
            return 0, "27.0.3"
        if cmd[:2] == ["docker", "ps"]:
            return (
                0,
                "vanilla-gha-runner-1\texited\tExited (0) 20 minutes ago\n"
                "vanilla-gha-runner-2\tpaused\tUp 15 minutes (Paused)",
            )
        return 0, "ok"

    full = ThrottleDecision(
        state="full_speed", recommended_workers=6, allow_gpu_librarian=True, low_priority=False, reasons=["PC free"]
    )
    r_full = sync_runners_with_throttle(cfg, full, runner_fn=_mock_docker_stopped_and_paused)
    assert [a["action"] for a in r_full["actions"]] == [
        "reenable_start",
        "restore_cpus",
        "unpause",
        "restore_cpus",
    ]
    assert ["docker", "start", "vanilla-gha-runner-1"] in executed
    assert ["docker", "unpause", "vanilla-gha-runner-2"] in executed
    assert ["docker", "update", "--cpus", "4", "vanilla-gha-runner-1"] in executed


def test_hourly_resource_check_cheap_models_and_schedule(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_DOCKER", "1")
    monkeypatch.setenv("VANILLA_SKIP_WSL_TASKLIST", "1")
    from vanilla.config import AgentName

    home = tmp_path / "hhome"
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    save_config(cfg, home=home)

    assert "haiku" in cheap_model_for(cfg, AgentName.CLAUDE).lower()
    assert "flash-lite" in cheap_model_for(cfg, AgentName.GEMINI).lower()

    res = run_hourly_resource_check(cfg, skip_agent=True, dry_run=True, home=home)
    assert res["ai_invoked"] is False
    assert Path(res["report_path"]).exists()
    assert "Hourly Resource & Runner Check" in Path(res["report_path"]).read_text(encoding="utf-8")

    sched = render_hourly_runner_schedule(cfg)
    assert sched["cron"] == "0 * * * * vanilla runners hourly"
    assert "OnCalendar=hourly" in sched["systemd_timer"]
    assert "Vanilla-Hourly-Runners" in sched["windows_powershell"]


def test_runners_cli_and_mcp_tools(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_DOCKER", "1")
    monkeypatch.setenv("VANILLA_SKIP_WSL_TASKLIST", "1")
    home = tmp_path / "rhome"
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    save_config(cfg, home=home)
    monkeypatch.setenv("VANILLA_HOME", str(home))

    runner = CliRunner()
    r_plan = runner.invoke(app, ["runners", "plan", "--json", "--save"])
    assert r_plan.exit_code == 0, r_plan.output
    pdata = json.loads(r_plan.output)
    assert "recommended_count" in pdata and "feasible" in pdata

    r_gen = runner.invoke(app, ["runners", "generate"])
    assert r_gen.exit_code == 0, r_gen.output
    assert (home / "generated" / "runners" / "docker-compose.yml").exists()

    r_sync = runner.invoke(app, ["runners", "sync", "--dry-run"])
    assert r_sync.exit_code == 0, r_sync.output

    r_hourly = runner.invoke(app, ["runners", "hourly", "--skip-agent", "--dry-run"])
    assert r_hourly.exit_code == 0, r_hourly.output
    assert "Hourly check complete" in r_hourly.output

    r_sched = runner.invoke(app, ["runners", "schedule"])
    assert r_sched.exit_code == 0, r_sched.output
    assert "0 * * * * vanilla runners hourly" in r_sched.output

    mcp = build_mcp_server(cfg=cfg, home=home)

    async def _run():
        tools = {t.name for t in await mcp.list_tools()}
        assert "runners_plan" in tools
        assert "runners_sync_throttle" in tools
        assert "runners_hourly_check" in tools
        _, p_out = await mcp.call_tool("runners_plan", {})
        assert "recommended_count" in json.loads(p_out["result"])
        _, s_out = await mcp.call_tool("runners_sync_throttle", {"dry_run": True})
        assert "state" in json.loads(s_out["result"])
        _, h_out = await mcp.call_tool("runners_hourly_check", {"skip_agent": True, "dry_run": True})
        assert "report_path" in json.loads(h_out["result"])

    asyncio.run(_run())
