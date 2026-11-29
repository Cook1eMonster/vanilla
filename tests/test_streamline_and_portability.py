"""Fast offline tests for Phase 1 streamlining, MCP profiles, lazy CLI startup, `vanilla dash` & Windows/Mac portability."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from vanilla.agents.claude import ClaudeBackend
from vanilla.cli import app
from vanilla.config import ProjectConfig, VanillaConfig, save_config
from vanilla.local_runners import render_hourly_runner_schedule
from vanilla.mcp_server import MCP_CORE_TOOLS, build_mcp_server
from vanilla.routines import render_schedule_instructions
from vanilla.safety import render_git_safety_hook
from vanilla.templates import resolve_mcp_stdio_command


def test_mcp_profiles_cut_schema_overhead_by_default(tmp_path: Path):
    home = tmp_path / "mhome"
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    save_config(cfg, home=home)

    async def _counts():
        core = {t.name for t in await build_mcp_server(cfg=cfg, home=home, profile="core").list_tools()}
        studio = {t.name for t in await build_mcp_server(cfg=cfg, home=home, profile="studio").list_tools()}
        ops = {t.name for t in await build_mcp_server(cfg=cfg, home=home, profile="ops").list_tools()}
        full = {t.name for t in await build_mcp_server(cfg=cfg, home=home, profile="full").list_tools()}
        return core, studio, ops, full

    core, studio, ops, full = asyncio.run(_counts())
    assert core == MCP_CORE_TOOLS
    assert len(core) == 12
    assert core < studio < full
    assert core < ops < full
    assert len(full) >= 40


def test_cli_lazy_imports_skip_langgraph_and_mcp_at_startup():
    # Importing vanilla.cli in a clean subprocess must NOT eagerly import langgraph or mcp
    code = (
        "import sys, vanilla.cli; "
        "bad = [m for m in ('langgraph', 'mcp') if m in sys.modules]; "
        "assert not bad, f'Eagerly imported heavy modules: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_windows_and_macos_portability_fixes():
    # 1. Git hook uses POSIX #!/bin/sh so Git for Windows sh.exe, macOS, and Linux all execute it
    hook = render_git_safety_hook(strict=True)
    assert hook.startswith("#!/bin/sh\n")
    assert "pipefail" not in hook

    # 2. ClaudeBackend includes native Windows npm .cmd path
    c_paths = [str(p).replace("\\", "/") for p in ClaudeBackend().candidate_paths()]
    assert any(p.endswith("AppData/Roaming/npm/claude.cmd") for p in c_paths)

    # 3. Resolved MCP stdio command uses --profile core by default and points to a real executable
    cmd = resolve_mcp_stdio_command(profile="core")
    assert "--profile" in cmd and "core" in cmd
    assert Path(cmd[0]).exists() or cmd[0] == "vanilla"

    # 4. Both weekly and hourly schedulers emit native macOS launchd plists
    cfg = VanillaConfig()
    w = render_schedule_instructions(cfg)
    h = render_hourly_runner_schedule(cfg)
    assert "<plist version=\"1.0\">" in w["macos_launchd_plist"]
    assert "<plist version=\"1.0\">" in h["macos_launchd_plist"]


def test_vanilla_dash_cockpit_before_and_after_onboarding(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_WSL_TASKLIST", "1")
    home = tmp_path / "dhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))
    runner = CliRunner()

    # Before onboarding -> friendly 2-step guide
    r0 = runner.invoke(app, ["dash"])
    assert r0.exit_code == 0, r0.output
    assert "vanilla onboard" in r0.output

    # After onboarding -> full 1-screen cockpit
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo-clinic", path=str(tmp_path)),
    )
    save_config(cfg, home=home)
    r1 = runner.invoke(app, ["dash"])
    assert r1.exit_code == 0, r1.output
    assert "Vanilla Terminal Cockpit" in r1.output
    assert "demo-clinic" in r1.output
    assert "PC Guard:" in r1.output
