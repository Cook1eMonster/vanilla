"""Fast offline tests for Hardware-Sized Local Docker GitHub Actions Runners & Auto-Throttle Feedback Loop."""

from __future__ import annotations

import asyncio
import json
from datetime import date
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
    GitHubQuotaProbe,
    apply_recovery_hysteresis,
    cheap_model_for,
    compute_optimal_runner_plan,
    decide_ci_routing,
    probe_github_actions_quota,
    render_hourly_runner_schedule,
    render_runners_compose_yaml,
    run_hourly_resource_check,
    sync_runners_with_throttle,
    trigger_agentic_autothrottle,
    write_runners_compose,
)
from vanilla.mcp_server import build_mcp_server
from vanilla.resource_monitor import (
    GpuLiveStats,
    ProcessEntry,
    ResourceSnapshot,
    ThrottleDecision,
    diagnose_system_issues,
    evaluate_throttle,
)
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

    # Safe by default: CI jobs get no handle on the host's Docker unless the owner opts in.
    assert "docker.sock" not in yml_text
    assert all("volumes" not in svc for svc in parsed["services"].values())
    cfg.local_runners.allow_docker_in_jobs = True
    opted_in = render_runners_compose_yaml(cfg)
    assert yaml.safe_load(opted_in)["services"]["vanilla-gha-runner-1"]["volumes"] == [
        "/var/run/docker.sock:/var/run/docker.sock"
    ]
    assert "allow_docker_in_jobs` is on" in opted_in
    cfg.local_runners.allow_docker_in_jobs = False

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
    assert "Resource & Auto-Throttle Check" in Path(res["report_path"]).read_text(encoding="utf-8")

    sched = render_hourly_runner_schedule(cfg)
    assert sched["cron"] == "0 * * * * vanilla runners hourly"
    assert "OnCalendar=hourly" in sched["systemd_timer"]
    assert "Vanilla-Hourly-Runners" in sched["windows_powershell"]


def test_event_driven_agentic_autothrottle_triggers_only_on_high_load_with_cooldown_and_floor(tmp_path: Path):
    home = tmp_path / "ahome"
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    save_config(cfg, home=home)

    calls: list[tuple[str, str]] = []

    def _mock_haiku(prompt: str, model: str, agent) -> str:
        calls.append((agent.value, model))
        return json.dumps(
            {
                "action": "disable_runners",
                "reason": "Unlisted 3D game MyIndieGame.exe using 78% GPU",
                "suspected_cause": "Unlisted game",
                "user_alert": "",
            }
        )

    # 1. Calm PC -> tripwire does NOT fire -> 0 AI tokens spent
    calm = ResourceSnapshot(
        sampled_at="2026-11-29T14:30:00+01:00",
        cpu_pct=12.0,
        ram_total_gb=32.0,
        ram_available_gb=22.0,
        ram_used_pct=31.0,
        swap_used_pct=2.0,
        disk_free_gb=200.0,
    )
    base_calm = evaluate_throttle(calm, cfg.resource_guard, base_workers=4)
    dec_calm, meta_calm = trigger_agentic_autothrottle(
        cfg, calm, base_calm, [], home=home, ai_caller=_mock_haiku
    )
    assert dec_calm.state == "full_speed"
    assert meta_calm["triggered_by_high_load"] is False
    assert meta_calm["ai_invoked"] is False
    assert len(calls) == 0

    # 2. High resource utilization (unlisted game spikes GPU to 78%) -> triggers Haiku once
    busy = ResourceSnapshot(
        sampled_at="2026-11-29T14:31:00+01:00",
        cpu_pct=82.0,
        ram_total_gb=32.0,
        ram_available_gb=14.0,
        ram_used_pct=56.0,
        swap_used_pct=5.0,
        disk_free_gb=200.0,
        gpus=[GpuLiveStats(name="RTX 3080", utilization_pct=78.0, vram_used_mb=7200, vram_total_mb=12288, vram_used_pct=58.6, temperature_c=68)],
        top_cpu_processes=[ProcessEntry(pid=777, name="MyIndieGame.exe", cpu_pct=65.0, ram_mb=6200.0)],
    )
    base_busy = evaluate_throttle(busy, cfg.resource_guard, base_workers=4)
    issues_busy = diagnose_system_issues(busy, cfg.resource_guard)
    dec_busy, meta_busy = trigger_agentic_autothrottle(
        cfg, busy, base_busy, issues_busy, home=home, ai_caller=_mock_haiku
    )
    assert meta_busy["triggered_by_high_load"] is True
    assert meta_busy["ai_invoked"] is True
    assert dec_busy.state == "standstill"
    assert "haiku" in calls[0][1].lower()

    # 3. Sustained high load 10s later -> cooldown skips re-calling model (0 extra tokens!)
    _dec2, meta2 = trigger_agentic_autothrottle(
        cfg, busy, base_busy, issues_busy, home=home, ai_caller=_mock_haiku
    )
    assert meta2["cooldown_skipped"] is True
    assert meta2["ai_invoked"] is False
    assert len(calls) == 1

    # 4. Hard safety floor: even if model says `full_speed`, GPU overheating (>=83C) forces standstill!
    hot = ResourceSnapshot(
        sampled_at="2026-11-29T14:35:00+01:00",
        cpu_pct=60.0,
        ram_total_gb=32.0,
        ram_available_gb=18.0,
        ram_used_pct=44.0,
        swap_used_pct=4.0,
        disk_free_gb=200.0,
        gpus=[GpuLiveStats(name="RTX 3080", utilization_pct=88.0, vram_used_mb=9000, vram_total_mb=12288, vram_used_pct=73.2, temperature_c=89)],
    )
    base_hot = evaluate_throttle(hot, cfg.resource_guard, base_workers=4)
    dec_hot, _meta_hot = trigger_agentic_autothrottle(
        cfg,
        hot,
        base_hot,
        diagnose_system_issues(hot, cfg.resource_guard),
        force_ai=True,
        home=home,
        ai_caller=lambda _p, _m, _a: '{"action": "full_speed", "reason": "looks fine"}',
    )
    assert dec_hot.state == "standstill"
    assert any("safety floor" in r.lower() for r in dec_hot.reasons)


def test_instant_brakes_and_hysteresis_gas_pedal_recovery(tmp_path: Path):
    home = tmp_path / "ghome"
    cfg = VanillaConfig(
        project=ProjectConfig(name="demo", path=str(tmp_path)),
        local_runners=LocalRunnersConfig(enabled=True, runner_count=2, cpus_per_runner=3.0, memory_gb_per_runner=4.0),
    )
    cfg.hardware.recommended_test_workers = 6
    cfg.resource_guard.recovery_stable_sec = 90
    save_config(cfg, home=home)

    t0 = 1_700_000_000.0
    busy = ResourceSnapshot(
        sampled_at="2026-11-29T14:35:00+01:00",
        cpu_pct=80.0,
        ram_total_gb=32.0,
        ram_available_gb=14.0,
        ram_used_pct=56.0,
        swap_used_pct=4.0,
        disk_free_gb=200.0,
        detected_foreground_apps=["eldenring.exe"],
    )
    free = ResourceSnapshot(
        sampled_at="2026-11-29T14:37:00+01:00",
        cpu_pct=10.0,
        ram_total_gb=32.0,
        ram_available_gb=24.0,
        ram_used_pct=25.0,
        swap_used_pct=2.0,
        disk_free_gb=200.0,
    )

    # 1. Game starts -> INSTANT BRAKES (0s delay)
    raw_busy = evaluate_throttle(busy, cfg.resource_guard, base_workers=6)
    dec1, m1 = apply_recovery_hysteresis(busy, raw_busy, cfg, home=home, now_epoch=t0)
    assert dec1.state == "standstill"
    assert m1["gas_pedal_applied"] is False

    # 2. Brief 20s loading-screen dip -> holds standstill, does NOT flap runners back on yet
    raw_free = evaluate_throttle(free, cfg.resource_guard, base_workers=6)
    dec2, m2 = apply_recovery_hysteresis(free, raw_free, cfg, home=home, now_epoch=t0 + 20.0)
    assert dec2.state == "standstill"
    assert m2["transition"] == "recovery_confirming"
    assert m2["waiting_recovery_sec"] > 0

    # 3. Still free 95s after recovery started -> PUSHES THE GAS PEDAL BACK TO FULL SPEED!
    dec3, m3 = apply_recovery_hysteresis(free, raw_free, cfg, home=home, now_epoch=t0 + 115.0)
    assert dec3.state == "full_speed"
    assert dec3.recommended_workers == 6
    assert dec3.allow_gpu_librarian is True
    assert m3["gas_pedal_applied"] is True
    assert "gas pedal" in dec3.reasons[0].lower()

    # 4. Sync with Docker immediately re-enables stopped runners (`docker start`) & restores full CPUs
    cmds: list[list[str]] = []

    def _mock_docker(cmd: list[str]) -> tuple[int, str]:
        cmds.append(cmd)
        if cmd[:2] == ["docker", "info"]:
            return 0, "27.0.3"
        if cmd[:2] == ["docker", "ps"]:
            return 0, "vanilla-gha-runner-1\texited\tExited (0) 10m ago"
        return 0, "ok"

    sync = sync_runners_with_throttle(cfg, dec3, runner_fn=_mock_docker)
    assert ["docker", "start", "vanilla-gha-runner-1"] in cmds
    assert ["docker", "update", "--cpus", "3", "vanilla-gha-runner-1"] in cmds
    assert [a["action"] for a in sync["actions"]] == ["reenable_start", "restore_cpus"]


def test_brief_cpu_gpu_spikes_are_ignored_until_sustained_30s(tmp_path: Path):
    home = tmp_path / "shome"
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    cfg.resource_guard.brake_sustained_sec = 30
    save_config(cfg, home=home)

    t0 = 1_700_001_000.0
    gpu_spike = ResourceSnapshot(
        sampled_at="2026-11-29T14:40:00+01:00",
        cpu_pct=82.0,
        ram_total_gb=32.0,
        ram_available_gb=18.0,
        ram_used_pct=44.0,
        swap_used_pct=2.0,
        disk_free_gb=200.0,
        gpus=[
            GpuLiveStats(
                name="RTX 3080",
                utilization_pct=70.0,
                vram_used_mb=6500,
                vram_total_mb=12288,
                vram_used_pct=52.9,
                temperature_c=64,
            )
        ],
    )
    calm = ResourceSnapshot(
        sampled_at="2026-11-29T14:40:15+01:00",
        cpu_pct=15.0,
        ram_total_gb=32.0,
        ram_available_gb=22.0,
        ram_used_pct=31.0,
        swap_used_pct=2.0,
        disk_free_gb=200.0,
    )
    raw_spike = evaluate_throttle(gpu_spike, cfg.resource_guard, base_workers=4)
    raw_calm = evaluate_throttle(calm, cfg.resource_guard, base_workers=4)
    assert raw_spike.state == "standstill"

    # 1. Spike starts at t0 -> stays FULL SPEED (debouncing)
    d0, m0 = apply_recovery_hysteresis(gpu_spike, raw_spike, cfg, home=home, now_epoch=t0)
    assert d0.state == "full_speed"
    assert m0["transition"] == "spike_debouncing"

    # 2. Still spiking at t0 + 15s (< 30s) -> still ignored, 0 false braking
    d1, m1 = apply_recovery_hysteresis(gpu_spike, raw_spike, cfg, home=home, now_epoch=t0 + 15.0)
    assert d1.state == "full_speed"
    assert m1["waiting_brake_sec"] == 15

    # 3. Spike drops at t0 + 20s -> resets cleanly; a new spike at t0 + 25s starts fresh
    apply_recovery_hysteresis(calm, raw_calm, cfg, home=home, now_epoch=t0 + 20.0)
    d_fresh, m_fresh = apply_recovery_hysteresis(gpu_spike, raw_spike, cfg, home=home, now_epoch=t0 + 25.0)
    assert d_fresh.state == "full_speed"
    assert m_fresh["waiting_brake_sec"] == 30

    # 4. Now sustained for 32s (>= 30s) -> TRIPS THE BRAKES!
    d_trip, m_trip = apply_recovery_hysteresis(gpu_spike, raw_spike, cfg, home=home, now_epoch=t0 + 57.0)
    assert d_trip.state == "standstill"
    assert m_trip["waiting_brake_sec"] == 0
    assert "sustained high utilization" in d_trip.reasons[0].lower()


def test_cloud_first_local_fallback_adapts_to_upgrades_paid_minutes_and_reset_day(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    monkeypatch.setenv("VANILLA_SKIP_DOCKER", "1")
    home = tmp_path / "rhome"
    cfg = VanillaConfig(
        project=ProjectConfig(name="priv-app", path=str(tmp_path), remote="https://github.com/org/priv-app.git"),
        local_runners=LocalRunnersConfig(
            enabled=True,
            routing_mode="cloud_first_local_fallback",
            billing_reset_day=15,
            runner_count=2,
        ),
    )
    save_config(cfg, home=home)

    # 1. Free user under live GitHub cap (450/2000) -> stay on CLOUD, local runners OFF (0% PC load)
    q_under = GitHubQuotaProbe(source="github_api", included_minutes=2000, total_minutes_used=450, total_paid_minutes_used=0, billing_reset_day=15)
    d1 = decide_ci_routing(cfg, q_under, today=date(2026, 11, 20), home=home)
    assert d1.target == "cloud"
    assert d1.should_local_runners_be_active is False

    # 2. Free cap exhausted (1980/2000) -> switch to LOCAL DOCKER FALLBACK ($0 bill)
    q_full = GitHubQuotaProbe(source="github_api", included_minutes=2000, total_minutes_used=1980, total_paid_minutes_used=0, billing_reset_day=15)
    d2 = decide_ci_routing(cfg, q_full, today=date(2026, 11, 25), home=home)
    assert d2.target == "local_fallback"
    assert d2.should_local_runners_be_active is True
    assert d2.rerun_commands

    # 3. User UPGRADES account (Free 2000 -> Pro 3000) -> live API detects 1980/3000 -> auto-returns to CLOUD!
    q_upgraded = GitHubQuotaProbe(source="github_api", included_minutes=3000, total_minutes_used=1980, total_paid_minutes_used=0, billing_reset_day=15)
    d3 = decide_ci_routing(cfg, q_upgraded, today=date(2026, 11, 26), home=home)
    assert d3.target == "cloud"
    assert d3.should_local_runners_be_active is False

    # 4. User BUYS paid minutes (`allow_paid_github_overage=True`) -> stays on CLOUD even above included cap
    cfg.local_runners.allow_paid_github_overage = True
    d4 = decide_ci_routing(cfg, q_full, today=date(2026, 11, 27), home=home)
    assert d4.target == "cloud"
    assert d4.should_local_runners_be_active is False
    cfg.local_runners.allow_paid_github_overage = False

    # 5. Even when billing API is restricted/offline: real spending-limit failure latches local fallback,
    #    and the monthly reset day (Dec 15) automatically clears the latch back to CLOUD!
    q_blocked = GitHubQuotaProbe(
        source="workflow_failure_fallback",
        billing_block_detected=True,
        failed_pr_run_ids=[98765],
        billing_reset_day=15,
    )
    d5 = decide_ci_routing(cfg, q_blocked, today=date(2026, 11, 28), home=home)
    assert d5.target == "local_fallback"
    assert any("98765" in c for c in d5.rerun_commands)

    q_offline = GitHubQuotaProbe(source="offline", billing_reset_day=15)
    assert decide_ci_routing(cfg, q_offline, today=date(2026, 12, 10), home=home).target == "local_fallback"
    # Dec 15 = new billing cycle! Automatically switches back to GitHub's fresh cloud gift
    d_reset = decide_ci_routing(cfg, q_offline, today=date(2026, 12, 15), home=home)
    assert d_reset.target == "cloud"
    assert d_reset.should_local_runners_be_active is False

    # 6. Public repo ALWAYS stays on cloud (unlimited free & home runners unsafe on public PRs)
    q_pub = GitHubQuotaProbe(source="github_api", repo_is_public=True, billing_block_detected=True)
    d_pub = decide_ci_routing(cfg, q_pub, today=date(2026, 11, 29), home=home)
    assert d_pub.target == "cloud"
    assert d_pub.should_local_runners_be_active is False

    # 7. Live GitHub probe parses real API shape & auto-detects account creation day
    def _mock_gh(args: list[str]) -> tuple[int, str]:
        if args[:2] == ["api", "repos/org/priv-app"]:
            return 0, "true"
        if args[:2] == ["api", "user"]:
            return 0, "2023-06-19T10:00:00Z"
        if "settings/billing/actions" in " ".join(args):
            return 0, json.dumps({"included_minutes": 3000, "total_minutes_used": 620, "total_paid_minutes_used": 0})
        return 0, json.dumps({"workflow_runs": []})

    cfg.local_runners.billing_reset_day = None
    live_probe = probe_github_actions_quota(cfg, gh_fn=_mock_gh)
    assert live_probe.source == "github_api"
    assert live_probe.included_minutes == 3000.0
    assert live_probe.total_minutes_used == 620.0
    assert live_probe.billing_reset_day == 19

    # 8. Dual-mode CI template + CLI `vanilla runners route --json` + MCP `runners_ci_routing`
    dual_ci = render_github_ci_workflow(
        ["python"], "main", self_hosted_labels=["self-hosted", "vanilla-local"], cloud_first_local_fallback=True
    )
    assert "workflow_dispatch:" in dual_ci
    assert "ubuntu-latest" in dual_ci
    assert "self-hosted" in dual_ci

    monkeypatch.setenv("VANILLA_HOME", str(home))
    runner = CliRunner()
    r_route = runner.invoke(app, ["runners", "route", "--json", "--reset-day", "19"])
    assert r_route.exit_code == 0, r_route.output
    rdata = json.loads(r_route.output)
    assert rdata["decision"]["target"] in ("cloud", "local_fallback")

    mcp = build_mcp_server(cfg=cfg, home=home)

    async def _run():
        tools = {t.name for t in await mcp.list_tools()}
        assert "runners_ci_routing" in tools
        _, out = await mcp.call_tool("runners_ci_routing", {})
        assert "routing" in json.loads(out["result"])

    asyncio.run(_run())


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
