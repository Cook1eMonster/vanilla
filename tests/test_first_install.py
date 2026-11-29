"""Offline tests for dependency checks and installs: the first-install scripts and `vanilla start`."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

import vanilla.cli as cli_module
from vanilla.cli import app
from vanilla.config import (
    AgentName,
    EnvironmentProfile,
    HardwareProfile,
    ToolAvailability,
    VanillaConfig,
    save_config,
)
from vanilla.installer import build_install_plan
from vanilla.launcher import (
    CLAUDE_INSTALL_POSIX,
    CLAUDE_INSTALL_WINDOWS,
    StartCheck,
    check_core_tools,
    install_command,
    install_missing,
)
from vanilla.updater import UpdateStatus

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = ROOT / "install.sh"
INSTALL_PS1 = ROOT / "install.ps1"

# The vendors' own install commands, as their documentation gives them.
UV_POSIX = "curl -LsSf https://astral.sh/uv/install.sh | sh"
UV_WINDOWS = "irm https://astral.sh/uv/install.ps1 | iex"
CLAUDE_POSIX = "curl -fsSL https://claude.ai/install.sh | bash"
CLAUDE_WINDOWS = "irm https://claude.ai/install.ps1 | iex"
HOMEBREW = '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'


def test_install_scripts_use_the_vendors_own_commands_and_ask_first():
    sh = INSTALL_SH.read_bytes().decode("utf-8")
    assert sh.startswith("#!/usr/bin/env bash\n") and "\r" not in sh  # CRLF would break it on a Mac
    for command in (UV_POSIX, CLAUDE_POSIX, HOMEBREW, "xcode-select --install", "brew install gh"):
        assert command in sh, command
    # Nothing is installed before the question, and --check leaves before any installer.
    assert sh.index('ask "Install what is missing now?"') < sh.index(UV_POSIX)
    assert sh.index('if [ "$CHECK_ONLY" -eq 1 ]; then') < sh.index(UV_POSIX)
    # Homebrew asks for the computer's password, so its question defaults to no.
    assert 'Install Homebrew?" n' in sh
    assert "sudo npm" not in sh and "npm install" not in sh  # Claude Code's own installer needs no Node.js

    ps1 = INSTALL_PS1.read_text(encoding="utf-8")
    for command in (UV_WINDOWS, CLAUDE_WINDOWS, "winget install --id Git.Git", "winget install --id GitHub.cli"):
        assert command in ps1, command
    assert ps1.index("Confirm-Step 'Install what is missing now?'") < ps1.index(UV_WINDOWS)
    assert ps1.index("if ($Check) {") < ps1.index(UV_WINDOWS)


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs bash on macOS or Linux")
def test_install_script_check_mode_reports_and_changes_nothing(tmp_path: Path):
    assert subprocess.run(["bash", "-n", str(INSTALL_SH)], capture_output=True).returncode == 0

    target = tmp_path / "vanilla-here"
    proc = subprocess.run(
        ["bash", str(INSTALL_SH), "--check", "--dir", str(target)],
        capture_output=True,
        text=True,
        timeout=60,
        env={"HOME": str(tmp_path), "PATH": "/usr/local/bin:/usr/bin:/bin"},
    )
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    for name in ("git", "uv", "claude", "gh", "Vanilla"):
        assert name in proc.stdout
    assert "would go in" in proc.stdout and not target.exists()  # report only: nothing downloaded
    assert not (tmp_path / ".local").exists()  # and nothing installed

    unknown = subprocess.run(["bash", str(INSTALL_SH), "--frobnicate"], capture_output=True, text=True)
    assert unknown.returncode == 2 and "Unknown option" in unknown.stdout


def test_install_commands_per_system(monkeypatch):
    assert install_command("claude", system="Darwin") == CLAUDE_INSTALL_POSIX
    assert install_command("claude", system="Linux") == CLAUDE_INSTALL_POSIX
    assert install_command("claude", system="Windows") == CLAUDE_INSTALL_WINDOWS
    assert CLAUDE_POSIX in CLAUDE_INSTALL_POSIX[-1] and CLAUDE_WINDOWS in CLAUDE_INSTALL_WINDOWS[-1]
    # On a Mac, git comes from Apple's own tools: this opens the system's install window.
    assert install_command("git", system="Darwin") == ["xcode-select", "--install"]

    monkeypatch.setattr("vanilla.launcher.shutil.which", lambda name: "/usr/bin/apt-get" if name == "apt-get" else None)
    assert install_command("git", system="Linux") == ["sudo", "apt-get", "install", "-y", "git"]
    monkeypatch.setattr("vanilla.launcher.shutil.which", lambda _name: None)
    assert install_command("git", system="Linux") == []  # no known package manager: not automated
    assert install_command("uv", system="Darwin") == []  # Vanilla is run by uv, so it cannot be missing here

    # `vanilla setup` installs Claude Code the same way, not through npm.
    env = EnvironmentProfile(os_name="Darwin", tools={"claude": ToolAvailability(installed=False)})
    plan = build_install_plan(env, HardwareProfile(ram_total_gb=16.0), desired_agents=[AgentName.CLAUDE])
    claude = next(a for a in plan.actions if a.component == "claude")
    assert claude.command == CLAUDE_INSTALL_POSIX
    windows = EnvironmentProfile(os_name="Windows", tools={})
    win_plan = build_install_plan(windows, HardwareProfile(ram_total_gb=16.0), desired_agents=[AgentName.CLAUDE])
    assert next(a for a in win_plan.actions if a.component == "claude").command == CLAUDE_INSTALL_WINDOWS


def test_install_missing_runs_only_what_is_missing_and_installable(monkeypatch):
    ran: list[list[str]] = []
    checks = [
        StartCheck("git", "ok", "fine", install=["should-not-run"]),
        StartCheck("AI assistant", "missing", "none yet", install=["install-claude"]),
        StartCheck("uv", "missing", "cannot automate"),
        StartCheck("Docker", "optional", "not running", install=["should-not-run"]),
    ]
    assert install_missing(checks, run_fn=lambda cmd: ran.append(cmd) or 0) == [("AI assistant", True)]
    assert ran == [["install-claude"]]
    assert install_missing(checks, run_fn=lambda _cmd: 1) == [("AI assistant", False)]

    # Tests and CI set this so that nothing real is ever installed.
    monkeypatch.setenv("VANILLA_SKIP_INSTALL", "1")
    monkeypatch.setattr("vanilla.launcher._run_installer", lambda _cmd: pytest.fail("must not run an installer"))
    assert install_missing(checks) == []


def test_core_tool_check_marks_what_vanilla_can_install(monkeypatch):
    monkeypatch.setattr("vanilla.launcher.shutil.which", lambda name: None if name == "git" else f"/usr/bin/{name}")
    monkeypatch.setattr("vanilla.launcher.get_backend", lambda _a: type("B", (), {"find_binary": lambda self: None})())
    checks = {c.name: c for c in check_core_tools(VanillaConfig(), system="Darwin")}
    assert checks["git"].state == "missing" and checks["git"].install == ["xcode-select", "--install"]
    assert checks["git"].fix == ""  # no manual instruction needed when Vanilla can do it
    assert checks["uv"].state == "ok" and checks["uv"].install == []
    assert checks["AI assistant"].install == CLAUDE_INSTALL_POSIX


def test_start_offers_to_install_missing_tools_and_never_does_it_unasked(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))
    save_config(VanillaConfig(onboarded=True), home=home)
    missing = [
        StartCheck("git", "ok", "saves your work"),
        StartCheck("AI assistant", "missing", "Neither Claude Code nor Gemini CLI is installed yet.", install=["install-claude"]),
    ]
    monkeypatch.setattr(cli_module, "check_core_tools", lambda _cfg: missing)
    monkeypatch.setattr(cli_module, "ensure_docker_running", lambda **_k: StartCheck("Docker", "optional", "stubbed"))
    monkeypatch.setattr(cli_module, "cmd_dash", lambda: None)
    monkeypatch.setattr(cli_module, "check_for_update", lambda *_a: UpdateStatus("up_to_date", "Vanilla is up to date."))
    installs: list[int] = []
    monkeypatch.setattr(cli_module, "install_missing", lambda checks: installs.append(len(checks)) or [("AI assistant", True)])
    runner = CliRunner()

    # No person at the keyboard: say what is missing, install nothing.
    quiet = runner.invoke(app, ["start"])
    assert quiet.exit_code == 0 and "Missing: AI assistant" in quiet.output and installs == []

    monkeypatch.setattr(cli_module, "_stdin_is_interactive", lambda: True)
    declined = runner.invoke(app, ["start"], input="n\n")
    assert "Install now?" in declined.output and installs == []

    accepted = runner.invoke(app, ["start"], input="y\n")
    assert accepted.exit_code == 0, accepted.output
    # git, AI assistant, Docker and the note writer (not checked under the test safety net).
    assert installs == [4] and "AI assistant: installed" in accepted.output and "Note writer" in accepted.output

    # Nothing missing: no question at all.
    monkeypatch.setattr(cli_module, "check_core_tools", lambda _cfg: [StartCheck("git", "ok", "saves your work")])
    assert "Install now?" not in runner.invoke(app, ["start"]).output
