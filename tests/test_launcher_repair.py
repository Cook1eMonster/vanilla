"""Offline tests for the launcher's failure path: say so plainly, and in developer mode offer Claude."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

import vanilla.cli as cli_module
from vanilla.cli import app
from vanilla.launcher import (
    ASK_FOR_HELP,
    HANDOFF_DOC,
    REPAIR_PROMPT,
    dev_mode_marker,
    is_dev_mode,
    render_posix_launcher,
    render_windows_launcher,
    set_dev_mode,
)

ROOT = Path(__file__).resolve().parents[1]


def test_repair_prompt_is_safe_on_one_command_line_and_points_at_the_handoff():
    assert (ROOT / HANDOFF_DOC).is_file()  # the note the prompt sends Claude to really exists
    prompt = REPAIR_PROMPT.format(code="7")
    assert "exit code 7" in prompt and HANDOFF_DOC in prompt and "Do not push to main" in prompt
    for char in "\"'%&<>|()^`$\n":
        assert char not in REPAIR_PROMPT, f"{char!r} would break a shell or batch command line"


def test_developer_mode_is_a_plain_file_and_off_by_default(tmp_path: Path):
    home = tmp_path / "vhome"
    assert is_dev_mode(home) is False
    marker = set_dev_mode(True, home)
    assert marker == dev_mode_marker(home) == home / "dev-mode" and is_dev_mode(home)
    assert "vanilla shortcut --no-dev" in marker.read_text(encoding="utf-8")
    set_dev_mode(False, home)
    assert not marker.exists() and is_dev_mode(home) is False
    set_dev_mode(False, home)  # turning it off twice is fine


def test_launchers_offer_claude_only_in_developer_mode():
    posix = render_posix_launcher(Path("/Users/someone/vanilla"))
    assert 'if [ -f "$VANILLA_STATE/dev-mode" ] && command -v claude' in posix
    assert 'VANILLA_STATE="${VANILLA_HOME:-$HOME/.vanilla}"' in posix
    assert f'claude "{REPAIR_PROMPT.format(code="$code")}"' in posix
    assert ASK_FOR_HELP in posix and "Vanilla could not start (code $code)." in posix
    # The invitation to type commands is shown only after a successful start.
    assert 'if [ "$started" -eq 1 ]; then echo "Type  vanilla' in posix

    win = render_windows_launcher(Path(r"C:\Users\someone\vanilla"))
    assert 'if not exist "%DEVMARK%" goto nohelp' in win and "where claude >nul 2>nul || goto nohelp" in win
    assert f'claude "{REPAIR_PROMPT.format(code="%CODE%")}"' in win
    assert 'if defined VANILLA_HOME set "DEVMARK=%VANILLA_HOME%\\dev-mode"' in win
    assert f"echo {ASK_FOR_HELP}" in win
    assert win.count("\r\nuv run vanilla start\r\n") == 1  # one start line; retries jump back to it


def _stub(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _run_launcher(tmp_path: Path, *, exit_codes: str, dev: bool, answer: str, with_claude: bool = True) -> tuple[str, str, int]:
    """Run the real bash launcher with stand-ins for `uv` and `claude`. Returns (output, claude args, uv call count)."""
    vanilla_dir = tmp_path / "vanilla dir"
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    for folder in (vanilla_dir, home / ".vanilla", bin_dir):
        folder.mkdir(parents=True, exist_ok=True)
    (tmp_path / "codes").write_text(exit_codes, encoding="utf-8")
    # `uv` takes its next exit code from the list, so a test can script "fail, then work".
    _stub(
        bin_dir,
        "uv",
        f'echo x >> "{(tmp_path / "uv-calls").as_posix()}"\n'
        f'codes="{(tmp_path / "codes").as_posix()}"\n'
        'code=$(head -n 1 "$codes"); tail -n +2 "$codes" > "$codes.tmp"; mv "$codes.tmp" "$codes"\n'
        'exit "${code:-0}"',
    )
    if with_claude:
        _stub(bin_dir, "claude", f'printf "%s" "$1" > "{(tmp_path / "claude-args").as_posix()}"; pwd > "{(tmp_path / "claude-cwd").as_posix()}"')
    if dev:
        (home / ".vanilla" / "dev-mode").write_text("on\n", encoding="utf-8")

    script = tmp_path / "Vanilla.command"
    script.write_text(render_posix_launcher(vanilla_dir), encoding="utf-8", newline="\n")
    proc = subprocess.run(
        ["bash", str(script)],
        input=answer,
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "HOME": str(home),
            "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "SHELL": shutil.which("true") or "/usr/bin/true",  # the final interactive shell, made to exit at once
        },
    )
    claude_args = (tmp_path / "claude-args").read_text(encoding="utf-8") if (tmp_path / "claude-args").exists() else ""
    calls = len((tmp_path / "uv-calls").read_text(encoding="utf-8").split()) if (tmp_path / "uv-calls").exists() else 0
    return proc.stdout + proc.stderr, claude_args, calls


needs_posix_bash = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs bash on macOS or Linux")


@needs_posix_bash
def test_launcher_script_runs_restarts_and_reports_failure(tmp_path: Path):
    # A normal start, in a folder whose name has a space.
    out, claude_args, calls = _run_launcher(tmp_path / "ok", exit_codes="0\n", dev=False, answer="")
    assert "Type  vanilla" in out and "could not start" not in out and calls == 1 and claude_args == ""

    # After an update Vanilla asks to be started again; the launcher does so.
    out, _args, calls = _run_launcher(tmp_path / "update", exit_codes="75\n0\n", dev=False, answer="")
    assert calls == 2 and "Type  vanilla" in out

    # A failure for an everyday user: said plainly, no agent offered, no invitation to type commands.
    out, claude_args, calls = _run_launcher(tmp_path / "fail", exit_codes="1\n", dev=False, answer="y\n")
    assert "Vanilla could not start (code 1)." in out and ASK_FOR_HELP in out
    assert "Open Claude" not in out and claude_args == "" and calls == 1 and "Type  vanilla" not in out


@needs_posix_bash
def test_launcher_script_offers_claude_in_developer_mode(tmp_path: Path):
    # Developer mode, answer yes: Claude is opened in Vanilla's folder with the hand-off prompt,
    # then Vanilla is started again.
    out, claude_args, calls = _run_launcher(tmp_path / "yes", exit_codes="3\n0\n", dev=True, answer="y\n")
    assert "Open Claude to look at it?" in out and "Trying to start Vanilla again" in out
    assert claude_args == REPAIR_PROMPT.format(code="3")
    assert (tmp_path / "yes" / "claude-cwd").read_text(encoding="utf-8").strip().endswith("vanilla dir")
    assert calls == 2 and "Type  vanilla" in out

    # Developer mode, answer no (or just Enter): nothing is opened.
    out, claude_args, calls = _run_launcher(tmp_path / "no", exit_codes="3\n", dev=True, answer="\n")
    assert "Open Claude to look at it?" in out and claude_args == "" and calls == 1

    # Developer mode but Claude is not installed: fall back to the plain message.
    out, claude_args, _calls = _run_launcher(tmp_path / "noclaude", exit_codes="3\n", dev=True, answer="y\n", with_claude=False)
    assert "Open Claude" not in out and ASK_FOR_HELP in out and claude_args == ""


def test_shortcut_command_switches_developer_mode_and_says_so(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setattr(cli_module, "install_root", lambda: tmp_path)
    monkeypatch.setattr(cli_module, "create_desktop_shortcut", lambda _root: tmp_path / "Vanilla.command")
    runner = CliRunner()

    plain = runner.invoke(app, ["shortcut"])
    assert plain.exit_code == 0 and "Developer mode is on" not in plain.output and not is_dev_mode(home)

    on = runner.invoke(app, ["shortcut", "--dev"])
    assert on.exit_code == 0 and is_dev_mode(home)
    said = " ".join(on.output.split())  # the terminal wraps long lines
    assert "Developer mode is on" in said and "stop this copy from updating itself" in said
    assert is_dev_mode(home) and runner.invoke(app, ["shortcut"]).exit_code == 0 and is_dev_mode(home)  # left as it was

    off = runner.invoke(app, ["shortcut", "--no-dev"])
    assert off.exit_code == 0 and not is_dev_mode(home) and "Developer mode is on" not in off.output
