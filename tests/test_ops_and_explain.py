"""Fast offline tests for Production Ops autopilot, hardware maintenance, plain-English explain, and Antigravity files."""

from __future__ import annotations

import asyncio
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import ProjectConfig, ProjectType, VanillaConfig
from vanilla.mcp_server import build_mcp_server
from vanilla.ops import (
    inspect_production_ops,
    render_dependabot_yml,
    run_maintenance_check,
    setup_ops_service,
)
from vanilla.templates import apply_generated_files

runner = CliRunner()


def test_dependabot_and_ops_status_and_guides(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    home = tmp_path / "home"
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(
            name="demo",
            path=str(repo),
            project_type=ProjectType.MATURE,
            stack=["python", "typescript"],
        ),
    )

    # Initially missing Dependabot & CI
    items = {it.service: it for it in inspect_production_ops(cfg)}
    assert items["dependabot"].status == "missing"
    assert items["ci"].status == "missing"
    assert items["sentry"].status == "missing"
    assert items["resend"].status == "missing"

    # Generate Dependabot & CI directly into the repo
    res_dep = setup_ops_service(cfg, "dependabot", apply_files=True, home=home)
    res_ci = setup_ops_service(cfg, "ci", apply_files=True, home=home)
    assert (repo / ".github" / "dependabot.yml").exists()
    assert (repo / ".github" / "workflows" / "ci.yml").exists()
    assert "pip" in render_dependabot_yml(["python", "typescript"])
    assert "npm" in render_dependabot_yml(["python", "typescript"])
    assert res_dep["written"] and res_ci["written"]

    # After applying, CI and Dependabot show READY
    items_after = {it.service: it for it in inspect_production_ops(cfg)}
    assert items_after["dependabot"].status == "ready"
    assert items_after["ci"].status == "ready"

    # Sentry, Resend, and Domain guides generate cleanly
    for svc in ("sentry", "resend", "domain"):
        res = setup_ops_service(cfg, svc, home=home)
        assert Path(res["written"][0]).exists()
        assert res["guide"]

    # Antigravity instructions & MCP snippet are generated alongside Claude & Gemini
    apply_generated_files(cfg, home=home)
    assert (home / "generated" / "ANTIGRAVITY.md").exists()
    assert (home / "generated" / "antigravity-mcp.json").exists()

    # Maintenance check runs cleanly offline
    findings = run_maintenance_check(cfg, apply=False, home=home)
    areas = {f.area for f in findings}
    assert "Disk Space" in areas and "Memory (RAM)" in areas


def test_cli_explain_ops_maintain_and_mcp_ops_tools(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "my-app"
    proj.mkdir()
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    monkeypatch.setenv("VANILLA_SKIP_AUDIT", "1")

    assert runner.invoke(app, ["onboard", "--yes", "--project", str(proj), "--no-ai"]).exit_code == 0

    r_exp = runner.invoke(app, ["explain", "terminal"])
    assert r_exp.exit_code == 0 and "text-message box" in r_exp.output
    assert runner.invoke(app, ["explain"]).exit_code == 0

    assert runner.invoke(app, ["ops", "status"]).exit_code == 0
    r_dep = runner.invoke(app, ["ops", "setup", "dependabot", "--apply"])
    assert r_dep.exit_code == 0 and (proj / ".github" / "dependabot.yml").exists()
    assert runner.invoke(app, ["ops", "setup", "sentry"]).exit_code == 0
    assert runner.invoke(app, ["maintain", "--apply"]).exit_code == 0

    mcp = build_mcp_server(home=home)

    async def _check() -> None:
        names = {t.name for t in await mcp.list_tools()}
        assert {"ops_status", "ops_setup", "maintain_check"} <= names
        res = await mcp.call_tool("ops_status", {})
        assert "dependabot" in str(res)

    asyncio.run(_check())
