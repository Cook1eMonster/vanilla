"""Tests for dynamic lanes, queue parsing, coordinator state stamping, and weekly routines."""

from __future__ import annotations

from pathlib import Path

import pytest

from vanilla.config import AgentName, LaneConfig, ProjectConfig, ProjectType, VanillaConfig
from vanilla.coordinator import save_coordinator_state
from vanilla.lanes import check_lane_alerts, parse_queue, run_lane
from vanilla.routines import (
    deterministic_health_check,
    render_schedule_instructions,
    run_head_librarian,
    run_site_check,
    run_weekly_research,
)
from vanilla.templates import render_agent_instructions


def test_parse_queue_variants(tmp_path: Path) -> None:
    q = tmp_path / "queue.md"
    q.write_text(
        "# Queue\n"
        "- [x] T0 | build | opus | Already done\n"
        "- [ ] T1 | build | opus:high | Implement login\n"
        "- [ ] HOLD | check | default | Pause here\n"
        "- [ ] T2 | check | gemini-2.5-pro | Verify UI\n",
        encoding="utf-8",
    )
    items, done, malformed = parse_queue(q)
    assert done == 1
    assert malformed == 0
    assert len(items) == 3
    assert items[0].item_id == "T1" and items[0].model == "opus" and items[0].effort == "high"
    assert items[1].is_hold is True
    assert items[2].item_id == "T2" and items[2].kind == "check"


def test_run_lane_respects_stop_chain_and_dry_run(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "build-queue-primary.md").write_text(
        "- [ ] A1 | build | default | First task\n", encoding="utf-8"
    )
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(repo), project_type=ProjectType.GREENFIELD),
        lanes=[
            LaneConfig(
                name="primary",
                folder=str(repo),
                queue_file="docs/build-queue-primary.md",
                weight="primary",
                agent=AgentName.GEMINI,
            )
        ],
    )

    # Dry run succeeds cleanly
    logs: list[str] = []
    rc = run_lane(cfg, "primary", dry_run=True, home=tmp_path / "home", log_fn=logs.append)
    assert rc == 0
    assert any("gemini" in ln for ln in logs)

    # STOP-CHAIN stops with exit code 2 and is flagged by check_lane_alerts
    (repo / "STOP-CHAIN").write_text("pause\n", encoding="utf-8")
    rc2 = run_lane(cfg, "primary", dry_run=True, home=tmp_path / "home", log_fn=logs.append)
    assert rc2 == 2
    alerts = check_lane_alerts(cfg, min_free_ram_gb=0.0, home=tmp_path / "home")
    assert any("STOP-CHAIN" in a for a in alerts)


def test_save_coordinator_state_enforces_limit_and_stamps_clock(tmp_path: Path) -> None:
    st = tmp_path / "coordinator-state.md"
    st.write_text("# Coordinator State\n\n## Priorities\n- Build Vanilla\n", encoding="utf-8")
    res = save_coordinator_state(st)
    assert res["lines"] <= 100
    assert "Last saved:" in st.read_text(encoding="utf-8")

    # Over 100 lines must be rejected
    st.write_text("\n".join(f"line {i}" for i in range(105)), encoding="utf-8")
    with pytest.raises(ValueError, match="limit is 100"):
        save_coordinator_state(st)


def test_weekly_routines_dry_run_and_scheduler(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "bad.py").write_bytes(b"print('hi')\r\n")
    (repo / "README.md").write_text("See `docs/missing.md` for details.\n", encoding="utf-8")

    health = deterministic_health_check(repo)
    assert "bad.py" in health
    assert "docs/missing.md" in health

    home = tmp_path / "home"
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(repo), project_type=ProjectType.BROWNFIELD),
    )
    hl_path = run_head_librarian(cfg, skip_agent=True, home=home)
    wr_path = run_weekly_research(cfg, skip_network=True, home=home)
    sc_path = run_site_check(cfg, skip_agent=True, home=home)
    assert hl_path.exists()
    assert wr_path.exists()
    assert sc_path.exists()

    wr_text = wr_path.read_text(encoding="utf-8")
    assert "Software Vulnerabilities" in wr_text
    assert "Tech-Stack Updates" in wr_text
    assert "20%–40% Lane Sizing Budgets" in wr_text
    assert "200,000 – 400,000 tokens" in wr_text

    assert "Workstation Vitals" in sc_path.read_text(encoding="utf-8")

    # Verify OpenSpec, modern-web-guidance, PR simplify->review gate, and FP/DDD appear in generated instructions
    claude_inst = render_agent_instructions(cfg, AgentName.CLAUDE)
    gemini_inst = render_agent_instructions(cfg, AgentName.GEMINI)
    for text in (claude_inst, gemini_inst):
        assert "OpenSpec" in text
        assert "modern-web-guidance" in text
        assert "Code Simplification" in text
        assert "Code Review" in text
        assert "Pragmatic DDD" in text
        assert "Moderate FP" in text
        assert "20% and 40%" in text

    # Verify per-model 20%-40% token budget calculation
    win, lo_tok, hi_tok = cfg.metrics.context_budget_tokens("claude")
    assert (win, lo_tok, hi_tok) == (1_000_000, 200_000, 400_000)

    sched = render_schedule_instructions(cfg)
    assert "vanilla routine weekly" in sched["cron"]
    assert "Register-ScheduledTask" in sched["windows_powershell"]
    assert "OnCalendar=" in sched["systemd_timer"]
