"""Offline tests for the weekly system check (hardware & software change report)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import vanilla.system_check as system_check_module
from vanilla.cli import app
from vanilla.config import (
    EnvironmentProfile,
    GpuInfo,
    HardwareProfile,
    LaneConfig,
    LibrarianBenchmarkResult,
    LibrarianProfile,
    ProjectConfig,
    ToolAvailability,
    VanillaConfig,
    save_config,
)
from vanilla.discovery import compute_hardware_recommendations
from vanilla.governance import CONCLUSION_HEADING, run_ceo_review
from vanilla.observer import ledger_db_path, list_improvements
from vanilla.system_check import (
    NOT_FOUND,
    NOT_INSTALLED,
    SNAPSHOT_FILENAME,
    detect_setting_drift,
    diff_snapshots,
    run_weekly_system_check,
    snapshot_from_config,
    system_gaps,
    take_system_snapshot,
)
from vanilla.tools.external_librarian import ExternalStatus


@pytest.fixture(autouse=True)
def _no_real_librarian_probe(monkeypatch):
    """Keep these tests offline and identical on machines that do run a GPU Librarian server."""
    monkeypatch.setattr(
        system_check_module, "probe_librarian_server", lambda _url: ExternalStatus(False)
    )


def _hardware(
    *,
    ram_gb: float,
    cores: int = 8,
    threads: int = 16,
    gpu: GpuInfo | None = None,
    profile: LibrarianProfile = LibrarianProfile.FTS5_SYMBOL_EXACT,
) -> HardwareProfile:
    gpus = [gpu] if gpu else []
    max_lanes, test_workers, device = compute_hardware_recommendations(cores, threads, ram_gb, gpus)
    return HardwareProfile(
        cpu_model="Test CPU 9000",
        cpu_physical_cores=cores,
        cpu_logical_cores=threads,
        ram_total_gb=ram_gb,
        ram_available_gb=ram_gb / 2,
        disk_total_gb=1000.0,
        disk_free_gb=500.0,
        gpus=gpus,
        recommended_max_lanes=max_lanes,
        recommended_test_workers=test_workers,
        recommended_librarian_device=device,  # type: ignore[arg-type]
        recommended_librarian_profile=profile,
        benchmark=LibrarianBenchmarkResult(recommended_profile=profile),
    )


def _environment(**tools: str | None) -> EnvironmentProfile:
    return EnvironmentProfile(
        os_name="TestOS",
        os_release="11",
        python_version="3.12.4",
        tools={
            name: ToolAvailability(installed=version is not None, version=version)
            for name, version in tools.items()
        },
    )


def _packages(**versions: str):
    def _fn(names: tuple[str, ...]) -> dict[str, str]:
        return {name: versions.get(name.replace("-", "_"), NOT_INSTALLED) for name in names}

    return _fn


OLD_GPU = None
NEW_GPU = GpuInfo(name="Test RTX", vendor="NVIDIA", vram_mb=12288, driver="555.10")


def test_first_check_records_a_starting_point_and_reports_no_changes(tmp_path: Path):
    home = tmp_path / "vhome"
    cfg = VanillaConfig()  # never onboarded: no stored hardware at all

    out = run_weekly_system_check(
        cfg,
        home=home,
        hw=_hardware(ram_gb=16.0),
        env=_environment(git="git version 2.47.0"),
        packages_fn=_packages(torch="2.6.0"),
        today="2026-01-02",
    )
    text = out.read_text(encoding="utf-8")
    assert out.name == "system-check-brief-2026-01-02.md"
    assert "this is the first check" in text
    assert "Nothing to compare with yet." in text
    assert "All stored settings match this computer." in text
    assert "AI used:** none" in text
    assert CONCLUSION_HEADING in text and "No operational gaps detected" in text
    assert (home / "reports" / "2026-01-02" / "weekly-system-check.md").exists()

    saved = json.loads((home / SNAPSHOT_FILENAME).read_text(encoding="utf-8"))
    assert saved["current"]["hardware"]["RAM"] == "16.0 GB"
    assert saved["current"]["software"]["Package: torch"] == "2.6.0"
    assert saved["current"]["software"]["Package: fastembed"] == NOT_INSTALLED
    # Privacy: only model names and versions are stored.
    assert "hostname" not in json.dumps(saved).lower()
    assert list_improvements(db_path=ledger_db_path(home)) == []


def test_hardware_upgrade_is_reported_against_onboarding_and_files_proposals(tmp_path: Path):
    home = tmp_path / "vhome"
    cfg = VanillaConfig(
        project=ProjectConfig(name="demo", path=str(tmp_path)),
        hardware=_hardware(ram_gb=16.0),
        environment=_environment(git="git version 2.47.0", docker="Docker version 27.0"),
    )
    upgraded = _hardware(ram_gb=64.0, gpu=NEW_GPU, profile=LibrarianProfile.HYBRID_GPU_FULL)
    env_now = _environment(git="git version 2.48.1", docker=None)

    out = run_weekly_system_check(
        cfg, home=home, hw=upgraded, env=env_now, packages_fn=_packages(), today="2026-01-09"
    )
    text = out.read_text(encoding="utf-8")

    assert "Compared with:** what onboarding recorded" in text
    assert "**RAM:** 16.0 GB → 64.0 GB" in text
    assert "**GPU:** none → Test RTX (12288 MB)" in text
    assert "**GPU driver:** none → 555.10" in text
    assert "**Tool: git:** git version 2.47.0 → git version 2.48.1. Version changed." in text
    assert f"**Tool: docker:** Docker version 27.0 → {NOT_FOUND}" in text
    # Packages were not part of the onboarding record, so none is reported as a change.
    changed_section = text.split("## Settings that no longer match", 1)[0]
    assert "Package:" not in changed_section

    # Settings derived from the old hardware are called out, with the command that fixes them.
    assert "**Recommended build lanes:** 1 → 2" in text
    assert "**Librarian profile:** fts5-symbol-exact → hybrid-gpu-full" in text
    assert "`vanilla benchmark --save`" in text
    assert "Librarian profile this hardware qualifies for:** hybrid-gpu-full" in text
    assert "Librarian mode:** builtin (GPU Librarian server: not running)" in text

    # Proposals are grouped by the command that settles them: one for re-measuring the hardware,
    # one for `vanilla setup`. The plain version bump creates none.
    proposals = list_improvements(db_path=ledger_db_path(home))
    titles = [p["title"] for p in proposals]
    assert len(proposals) == 2
    assert all(t.startswith("[system] This computer changed: ") for t in titles)
    remeasure = next(p for p in proposals if "vanilla benchmark --save" in p["description"])
    assert "RAM 16.0 GB → 64.0 GB" in remeasure["title"]
    assert "Librarian profile fts5-symbol-exact → hybrid-gpu-full" in remeasure["title"]
    setup = next(p for p in proposals if "`vanilla setup`" in p["description"])
    assert "Tool: docker" in setup["title"] and "GPU driver" in setup["title"]
    assert not any("Tool: git" in t for t in titles)

    # A second run the same day still shows the upgrade, and does not duplicate proposals.
    again = run_weekly_system_check(
        cfg, home=home, hw=upgraded, env=env_now, packages_fn=_packages(), today="2026-01-09"
    )
    assert "**RAM:** 16.0 GB → 64.0 GB" in again.read_text(encoding="utf-8")
    assert len(list_improvements(db_path=ledger_db_path(home))) == len(proposals)

    # A week later nothing new changed, but the stale settings are still flagged.
    later = run_weekly_system_check(
        cfg, home=home, hw=upgraded, env=env_now, packages_fn=_packages(), today="2026-01-16"
    )
    later_text = later.read_text(encoding="utf-8")
    assert "Compared with:** the check from 2026-01-09" in later_text
    assert "- Nothing changed." in later_text
    assert "**Recommended build lanes:** 1 → 2" in later_text
    assert len(list_improvements(db_path=ledger_db_path(home))) == len(proposals)


def test_diff_ignores_facts_the_older_snapshot_never_recorded():
    hw = _hardware(ram_gb=32.0)
    before = take_system_snapshot(hw, _environment(git="2.47"), packages={"torch": "2.6.0"})
    after = take_system_snapshot(
        hw, _environment(git="2.47", uv="0.11"), packages={"torch": NOT_INSTALLED, "fastembed": "0.4.1"}
    )
    changes = diff_snapshots(before, after)
    assert [(c.item, c.before, c.after) for c in changes] == [("Package: torch", "2.6.0", NOT_INSTALLED)]
    assert diff_snapshots(None, after) == []

    # Only the removal becomes a proposal; version bumps and additions never do.
    bump = diff_snapshots(
        take_system_snapshot(hw, _environment(git="2.47"), packages={}),
        take_system_snapshot(hw, _environment(git="2.48"), packages={}),
    )
    assert len(bump) == 1 and system_gaps(bump, []) == []
    gaps = system_gaps(changes, [])
    assert len(gaps) == 1 and gaps[0].role == "system" and gaps[0].category == "tooling"


def test_setting_drift_covers_lanes_and_local_runners(tmp_path: Path):
    cfg = VanillaConfig(
        project=ProjectConfig(name="demo", path=str(tmp_path)),
        hardware=_hardware(ram_gb=64.0, cores=16, threads=32),
        lanes=[LaneConfig(name=f"lane{i}", folder=str(tmp_path)) for i in range(3)],
    )
    cfg.local_runners.enabled = True
    cfg.local_runners.runner_count = 3

    assert detect_setting_drift(cfg, cfg.hardware.model_copy(deep=True))[0].item == "Local CI runners"

    # The computer was downgraded: fewer lanes fit, and local runners are no longer advised.
    smaller = _hardware(ram_gb=8.0, cores=4, threads=8)
    items = {d.item: d for d in detect_setting_drift(cfg, smaller)}
    assert items["Enabled build lanes"].before == "3"
    assert items["Local CI runners"].after == "not recommended on this hardware"
    assert items["Local CI runners"].suggestion == "vanilla runners plan --save"

    # Never onboarded: there is nothing stored to drift from.
    assert detect_setting_drift(VanillaConfig(), smaller) == []
    assert snapshot_from_config(VanillaConfig()) is None


def test_ceo_strategy_includes_system_check_findings(tmp_path: Path):
    home = tmp_path / "vhome"
    cfg = VanillaConfig(
        project=ProjectConfig(name="demo", path=str(tmp_path)),
        hardware=_hardware(ram_gb=16.0),
    )
    run_weekly_system_check(
        cfg,
        home=home,
        hw=_hardware(ram_gb=64.0),
        env=_environment(),
        packages_fn=_packages(),
        today="2026-01-09",
    )
    rep_dir = home / "reports" / "2026-01-09"
    result = run_ceo_review(cfg, rep_dir, skip_agent=True, home=home)
    strategy = Path(result["strategy_path"]).read_text(encoding="utf-8")
    assert "[system] This computer changed: RAM 16.0 GB → 64.0 GB" in strategy
    assert "`vanilla benchmark --save`" in strategy


def test_weekly_cli_runs_the_system_check_first_and_can_switch_it_off(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setattr(system_check_module, "discover_hardware", lambda *_a, **_k: _hardware(ram_gb=32.0))
    monkeypatch.setattr(system_check_module, "discover_environment", lambda: _environment(git="2.47"))

    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    routine = cfg.weekly_routine
    routine.head_librarian_enabled = routine.research_enabled = routine.accountant_enabled = False
    routine.ceo_enabled = routine.site_check_enabled = False
    save_config(cfg, home=home)

    runner = CliRunner()
    weekly = runner.invoke(app, ["routine", "weekly", "--skip-agent", "--skip-network"])
    assert weekly.exit_code == 0, weekly.output
    assert "Pre-flight (System Check, no AI)" in weekly.output
    assert len(list((home / "reports").glob("system-check-brief-*.md"))) == 1

    manual = runner.invoke(app, ["routine", "system-check"])
    assert manual.exit_code == 0, manual.output
    assert "What changed since the last check" in manual.output

    for report in (home / "reports").glob("system-check-brief-*.md"):
        report.unlink()
    cfg.weekly_routine.system_check_enabled = False
    save_config(cfg, home=home)
    off = runner.invoke(app, ["routine", "weekly", "--skip-agent", "--skip-network"])
    assert off.exit_code == 0 and "System Check" not in off.output
    assert list((home / "reports").glob("system-check-brief-*.md")) == []
