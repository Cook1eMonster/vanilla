"""Offline tests for self-update (`vanilla update`), the launcher (`vanilla start`) and the desktop shortcut."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

import vanilla.cli as cli_module
from vanilla.cli import app
from vanilla.config import VanillaConfig, save_config
from vanilla.launcher import (
    StartCheck,
    check_core_tools,
    create_desktop_shortcut,
    ensure_docker_running,
    render_posix_launcher,
    render_windows_launcher,
)
from vanilla.local_runners import DockerStatus
from vanilla.updater import (
    RESTART_EXIT_CODE,
    UpdateResult,
    UpdateStatus,
    apply_update,
    check_for_update,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip()


def _identity(repo: Path) -> None:
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Test Dev")
    _git(repo, "config", "commit.gpgsign", "false")


@pytest.fixture
def published(tmp_path: Path) -> tuple[Path, Path]:
    """`origin` (what the owner pushes to), the owner's working copy, and a daughter's installed copy."""
    origin = tmp_path / "origin.git"
    owner = tmp_path / "owner"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(owner)], check=True)
    _identity(owner)
    _git(owner, "remote", "add", "origin", str(origin))
    (owner / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    _git(owner, "add", "-A")
    _git(owner, "commit", "-q", "-m", "first version")
    _git(owner, "push", "-q", "origin", "main")

    installed = tmp_path / "installed"
    subprocess.run(["git", "clone", "-q", str(origin), str(installed)], check=True)
    _identity(installed)
    return owner, installed


def _publish(owner: Path, name: str, message: str) -> None:
    (owner / name).write_text(message + "\n", encoding="utf-8")
    _git(owner, "add", "-A")
    _git(owner, "commit", "-q", "-m", message)
    _git(owner, "push", "-q", "origin", "main")


def test_update_is_found_listed_and_applied_by_fast_forward(published: tuple[Path, Path]):
    owner, installed = published
    assert check_for_update(installed).state == "up_to_date"

    _publish(owner, "a.txt", "Fix the cockpit colours")
    _publish(owner, "b.txt", "Add a weekly system check")
    status = check_for_update(installed)
    assert status.update_available and status.behind == 2
    assert status.changes == ["Add a weekly system check", "Fix the cockpit colours"]  # newest first
    assert "2 changes" in status.detail and status.current and status.latest and status.current != status.latest
    assert not (installed / "b.txt").exists()  # checking installs nothing

    synced: list[Path] = []
    result = apply_update(installed, sync_fn=lambda root: (synced.append(root) or 0, "ok"))
    assert result.updated and result.dependencies_synced and synced == [installed]
    assert (installed / "b.txt").exists()
    assert _git(installed, "rev-parse", "HEAD") == _git(owner, "rev-parse", "HEAD")  # identical to what was published
    assert check_for_update(installed).state == "up_to_date"
    assert apply_update(installed, sync_fn=lambda _r: (0, "")).updated is False  # nothing left to do

    # If installing dependencies fails, the code is still updated and the person is told how to finish.
    _publish(owner, "c.txt", "Another change")
    partial = apply_update(installed, sync_fn=lambda _r: (1, "locked file"))
    assert partial.updated and not partial.dependencies_synced and "open Vanilla again" in partial.detail


def test_update_never_touches_a_copy_with_local_work(published: tuple[Path, Path]):
    owner, installed = published
    _publish(owner, "a.txt", "New feature")

    # A hand-edited file: left alone, and said plainly.
    (installed / "pyproject.toml").write_text("edited by hand\n", encoding="utf-8")
    dirty = check_for_update(installed)
    assert dirty.state == "local_changes" and "changed by hand" in dirty.detail
    assert apply_update(installed, sync_fn=lambda _r: (0, "")).updated is False
    assert (installed / "pyproject.toml").read_text(encoding="utf-8") == "edited by hand\n"
    assert not (installed / "a.txt").exists()
    _git(installed, "checkout", "--", "pyproject.toml")

    # Its own commit: also left alone.
    (installed / "mine.txt").write_text("x\n", encoding="utf-8")
    _git(installed, "add", "-A")
    _git(installed, "commit", "-q", "-m", "my own change")
    assert check_for_update(installed).state == "local_changes"
    assert apply_update(installed, sync_fn=lambda _r: (0, "")).updated is False

    # A development branch (the owner's own workstation): updates are the owner's business.
    _git(installed, "switch", "-q", "-c", "feature")
    dev = check_for_update(installed)
    assert dev.state == "development_copy" and "feature" in dev.detail
    assert apply_update(installed, sync_fn=lambda _r: (0, "")).updated is False


def test_update_check_survives_being_offline_or_not_a_checkout(published: tuple[Path, Path], tmp_path: Path):
    _owner, installed = published
    _git(installed, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    offline = check_for_update(installed)
    assert offline.state == "offline" and "Could not reach GitHub" in offline.detail
    assert apply_update(installed, sync_fn=lambda _r: (0, "")).updated is False

    plain = tmp_path / "plain-folder"
    plain.mkdir()
    assert check_for_update(plain).state == "not_git"


def test_docker_is_started_only_when_installed_and_stopped():
    launched: list[list[str]] = []
    launch = lambda cmd: launched.append(cmd) or True  # noqa: E731

    missing = ensure_docker_running(status=DockerStatus(installed=False, daemon_running=False), launch_fn=launch)
    assert missing.state == "optional" and launched == []

    running = ensure_docker_running(status=DockerStatus(installed=True, daemon_running=True), launch_fn=launch)
    assert running.state == "ok" and launched == []

    stopped = DockerStatus(installed=True, daemon_running=False)
    started = ensure_docker_running(status=stopped, launch_fn=launch, system="Darwin")
    assert started.state == "starting" and launched == [["open", "-g", "-a", "Docker"]]

    # Opted out, or a start that fails: reported, never an error.
    assert ensure_docker_running(status=stopped, start=False, launch_fn=launch).state == "optional"
    assert ensure_docker_running(status=stopped, launch_fn=lambda _c: False, system="Darwin").state == "optional"
    assert len(launched) == 1


def test_skip_flag_means_docker_is_never_started(monkeypatch):
    """Tests and CI set VANILLA_SKIP_DOCKER=1: opening Vanilla there must not launch Docker Desktop."""
    monkeypatch.setenv("VANILLA_SKIP_DOCKER", "1")
    launched: list[list[str]] = []
    inspected: list[int] = []
    monkeypatch.setattr("vanilla.launcher.inspect_docker_status", lambda: inspected.append(1) or DockerStatus(True, False))
    skipped = ensure_docker_running(launch_fn=lambda cmd: launched.append(cmd) or True)
    assert skipped.state == "optional" and "Not checked" in skipped.detail
    assert launched == [] and inspected == []


def test_core_tool_check_names_what_is_missing(monkeypatch):
    monkeypatch.setattr("vanilla.launcher.shutil.which", lambda name: None if name == "uv" else f"/usr/bin/{name}")
    monkeypatch.setattr("vanilla.launcher.get_backend", lambda _a: type("B", (), {"find_binary": lambda self: None, "install_hint": lambda self: "install-hint"})())
    checks = {c.name: c for c in check_core_tools(VanillaConfig())}
    assert checks["git"].state == "ok"
    assert checks["uv"].state == "missing" and checks["uv"].fix
    assert checks["AI assistant"].state == "missing" and checks["AI assistant"].install  # Vanilla can install it


def test_desktop_shortcut_for_mac_windows_and_linux(tmp_path: Path):
    root = tmp_path / "My Apps" / "vanilla"
    root.mkdir(parents=True)

    mac = create_desktop_shortcut(root, desktop=tmp_path / "mac-desktop", system="Darwin")
    mac_text = mac.read_bytes().decode("utf-8")
    assert mac.name == "Vanilla.command" and mac_text.startswith("#!/bin/bash\n") and "\r" not in mac_text
    assert f"VANILLA_DIR='{root}'" in mac_text  # a folder with spaces is quoted
    assert "uv run vanilla start" in mac_text
    assert f'if [ "$code" -eq {RESTART_EXIT_CODE} ]; then continue; fi' in mac_text  # reruns itself after an update
    assert 'exec "${SHELL:-/bin/bash}" -i' in mac_text  # leaves a prompt open
    assert "/opt/homebrew/bin" in mac_text  # finds uv on Apple Silicon

    win = create_desktop_shortcut(root, desktop=tmp_path / "win-desktop", system="Windows")
    win_text = win.read_bytes().decode("utf-8")
    assert win.name == "Vanilla.cmd" and win_text.startswith("@echo off\r\n")
    assert f'cd /d "{root}"' in win_text and "uv run vanilla start" in win_text
    assert f'if "%CODE%"=="{RESTART_EXIT_CODE}" goto again' in win_text and "cmd /k" in win_text

    linux = create_desktop_shortcut(root, desktop=tmp_path / "linux-desktop", system="Linux", home=tmp_path / "vhome")
    assert linux.name == "vanilla.desktop" and "Terminal=true" in linux.read_text(encoding="utf-8")
    assert (tmp_path / "vhome" / "launch-vanilla.sh").read_text(encoding="utf-8") == render_posix_launcher(root)

    # A quote in the folder name cannot break out of the script's quoting.
    assert "'\"'\"'" in render_posix_launcher(Path("/Users/o'brien/vanilla"))
    assert render_windows_launcher(root).count("\r\nuv run vanilla start\r\n") == 1


def test_start_and_update_commands(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_DOCKER", "1")
    save_config(VanillaConfig(onboarded=False), home=home)
    monkeypatch.setattr(cli_module, "check_core_tools", lambda _cfg: [StartCheck("git", "ok", "saves your work")])
    # The cockpit samples the real machine (slow, and not what this test is about).
    monkeypatch.setattr(cli_module, "cmd_dash", lambda: cli_module.console.print("COCKPIT-SHOWN"))
    # Never touch the real Docker from a test, whatever the environment says.
    monkeypatch.setattr(cli_module, "ensure_docker_running", lambda **_k: StartCheck("Docker", "optional", "stubbed"))

    available = UpdateStatus(
        "update_available",
        "An update is available: 2 changes since your version.",
        current="aaa1111 (01 Jan 2026)",
        latest="bbb2222 (08 Jan 2026)",
        behind=2,
        changes=["Add a weekly system check", "Fix the cockpit colours"],
    )
    applied: list[str] = []
    monkeypatch.setattr(cli_module, "check_for_update", lambda: available)
    monkeypatch.setattr(cli_module, "apply_update", lambda: applied.append("x") or UpdateResult(True, "Updated to bbb2222.", True))
    runner = CliRunner()

    # Without a person at the keyboard nothing is installed; the update is only announced.
    quiet = runner.invoke(app, ["start"])
    assert quiet.exit_code == 0, quiet.output
    assert "An update is available" in quiet.output and "Add a weekly system check" in quiet.output
    assert "Run `vanilla update` to install it." in quiet.output and applied == []
    assert "Vanilla is not set up yet" in quiet.output  # first-time setup is offered, not forced
    assert quiet.output.rstrip().endswith("COCKPIT-SHOWN")  # the cockpit always comes last

    # A person who just presses Enter skips the update.
    monkeypatch.setattr(cli_module, "_stdin_is_interactive", lambda: True)
    save_config(VanillaConfig(onboarded=True), home=home)
    skipped = runner.invoke(app, ["start"], input="\n")
    assert skipped.exit_code == 0 and applied == []

    # Typing `update` installs it and asks the launcher to start again with the new version.
    updated = runner.invoke(app, ["start"], input="update\n")
    assert updated.exit_code == RESTART_EXIT_CODE and applied == ["x"]
    assert "Restarting with the new version" in updated.output

    # The check can be switched off, per run or in the config.
    assert "An update is available" not in runner.invoke(app, ["start", "--no-update-check"]).output
    cfg = VanillaConfig(onboarded=True)
    cfg.launcher.check_updates = False
    save_config(cfg, home=home)
    assert "An update is available" not in runner.invoke(app, ["start"]).output

    # `vanilla update --check` only looks; `vanilla update` installs.
    looked = runner.invoke(app, ["update", "--check"])
    assert looked.exit_code == 0 and "yours: aaa1111" in looked.output and applied == ["x"]
    done = runner.invoke(app, ["update"])
    assert done.exit_code == 0 and "Updated to bbb2222." in done.output and applied == ["x", "x"]

    monkeypatch.setattr(cli_module, "apply_update", lambda: UpdateResult(False, "The update could not be applied cleanly."))
    assert runner.invoke(app, ["update"]).exit_code == 1

    # The shortcut command needs a git checkout to point at.
    monkeypatch.setattr(cli_module, "install_root", lambda: None)
    assert runner.invoke(app, ["shortcut"]).exit_code == 1
    made: list[Path] = []
    monkeypatch.setattr(cli_module, "install_root", lambda: tmp_path)
    monkeypatch.setattr(cli_module, "create_desktop_shortcut", lambda root: made.append(root) or tmp_path / "Vanilla.command")
    shortcut = runner.invoke(app, ["shortcut"])
    assert shortcut.exit_code == 0 and made == [tmp_path] and "Shortcut created" in shortcut.output
