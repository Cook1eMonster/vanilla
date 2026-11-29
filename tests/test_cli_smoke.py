"""End-to-end CLI smoke tests using isolated VANILLA_HOME."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app

runner = CliRunner()


def test_cli_end_to_end_flow(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "vanilla-home"
    proj = tmp_path / "my-app"
    proj.mkdir()
    (proj / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")

    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    monkeypatch.setenv("VANILLA_SKIP_AUDIT", "1")

    # 1. Onboard non-interactively through all 9 LangGraph steps
    r_onboard = runner.invoke(app, ["onboard", "--yes", "--project", str(proj), "--no-ai"])
    assert r_onboard.exit_code == 0, r_onboard.output
    assert "Vanilla Onboarding Complete" in r_onboard.output

    # 2. Status & doctor
    assert runner.invoke(app, ["status"]).exit_code == 0
    assert runner.invoke(app, ["doctor"]).exit_code == 0

    # 3. Dynamic lanes: add, list, remove
    r_add = runner.invoke(
        app,
        ["lanes", "add", "docs-lane", "--folder", str(proj), "--agent", "gemini", "--create-queue"],
    )
    assert r_add.exit_code == 0, r_add.output
    r_list = runner.invoke(app, ["lanes", "list"])
    assert r_list.exit_code == 0 and "docs-lane" in r_list.output
    r_rm = runner.invoke(app, ["lanes", "remove", "docs-lane"])
    assert r_rm.exit_code == 0

    # 4. Direct Clock & Calculator tools
    r_calc = runner.invoke(app, ["tools", "calc", "pct(45, 90)"])
    assert r_calc.exit_code == 0 and "50" in r_calc.output
    r_clock = runner.invoke(app, ["tools", "clock", "--tz", "UTC"])
    assert r_clock.exit_code == 0 and "UTC" in r_clock.output

    # 5. Weekly 3-step routine dry run (offline) & schedule
    assert runner.invoke(app, ["routine", "weekly", "--skip-agent", "--skip-network"]).exit_code == 0
    assert runner.invoke(app, ["routine", "schedule"]).exit_code == 0

    # 6. Improvement request & list & observe (weekly self-audits already populated earlier IDs)
    r_imp = runner.invoke(app, ["improve", "request", "Add cost budget alert", "-c", "workflow"])
    assert r_imp.exit_code == 0 and "Logged improvement #" in r_imp.output
    imp_id = r_imp.output.split("Logged improvement #", 1)[1].split()[0].rstrip(":")
    assert runner.invoke(app, ["improve", "accept", imp_id]).exit_code == 0
    r_imp_list = runner.invoke(app, ["improve", "list"])
    assert r_imp_list.exit_code == 0 and "Add cost budget" in r_imp_list.output and "accepted" in r_imp_list.output
    assert runner.invoke(app, ["observe"]).exit_code == 0
