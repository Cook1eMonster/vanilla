"""What the desktop shortcut does: get this computer ready, then open the cockpit.

`vanilla start` checks for an update, checks that the tools Vanilla needs are there, starts
Docker if it is installed but not running, and runs first-time setup when needed. This module
holds the parts of that which are not about printing: the dependency checks, starting Docker,
and writing the desktop shortcut itself.

The shortcut is a small script, not an app: it opens a terminal in Vanilla's folder, runs
`vanilla start` (again after an update, so the new code is used), then leaves a prompt open.
"""

from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, VanillaConfig, vanilla_home
from vanilla.installer import _pkg_install_cmd
from vanilla.local_runners import DockerStatus, inspect_docker_status
from vanilla.updater import RESTART_EXIT_CODE

LaunchFn = Callable[[list[str]], bool]


RunInstallFn = Callable[[list[str]], int]

# The vendor's own installer for Claude Code (https://code.claude.com/docs/en/setup). It needs no Node.js.
CLAUDE_INSTALL_POSIX = ["bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash"]
CLAUDE_INSTALL_WINDOWS = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "irm https://claude.ai/install.ps1 | iex"]


@dataclass
class StartCheck:
    name: str
    state: str  # "ok" | "missing" | "starting" | "optional"
    detail: str
    fix: str = ""
    install: list[str] = field(default_factory=list)  # command that installs it, when Vanilla can


def _package_manager(system: str) -> str:
    if system == "Darwin":
        return "brew" if shutil.which("brew") else "manual"
    if system == "Windows":
        return "winget" if shutil.which("winget") else "manual"
    for pm in ("apt-get", "dnf"):
        if shutil.which(pm):
            return pm
    return "manual"


def install_command(tool: str, *, system: str | None = None) -> list[str]:
    """How to install a tool Vanilla needs on this kind of computer, or [] when it cannot be automated."""
    sysname = system or platform.system()
    if tool == "claude":
        return list(CLAUDE_INSTALL_WINDOWS if sysname == "Windows" else CLAUDE_INSTALL_POSIX)
    if tool == "git" and sysname == "Darwin":
        # git ships with Apple's Command Line Tools; this opens the system's own install window.
        return ["xcode-select", "--install"]
    if tool == "git":
        cmd, _elevated = _pkg_install_cmd(_package_manager(sysname), "git")
        return cmd
    return []


def check_core_tools(cfg: VanillaConfig, *, system: str | None = None) -> list[StartCheck]:
    """Fast presence checks (no version probing) for what Vanilla cannot work without."""
    checks: list[StartCheck] = []
    for tool, why in (("git", "saves and fetches your work"), ("uv", "installs and runs Vanilla")):
        found = shutil.which(tool)
        install = [] if found else install_command(tool, system=system)
        checks.append(
            StartCheck(
                tool,
                "ok" if found else "missing",
                why,
                "" if found or install else "vanilla setup --apply",
                install=install,
            )
        )

    installed = [agent.value for agent in AgentName if get_backend(agent).find_binary()]
    if installed:
        checks.append(StartCheck("AI assistant", "ok", f"{', '.join(installed)} installed"))
    else:
        checks.append(
            StartCheck(
                "AI assistant",
                "missing",
                "Neither Claude Code nor Gemini CLI is installed yet.",
                install=install_command("claude", system=system),
            )
        )
    return checks


def _run_installer(cmd: list[str]) -> int:
    """Run an installer attached to this terminal, so its progress and any password prompt are visible."""
    try:
        return subprocess.run(cmd, check=False).returncode  # noqa: S603 - fixed vendor commands only
    except OSError:
        return 127


def install_missing(checks: list[StartCheck], *, run_fn: RunInstallFn | None = None) -> list[tuple[str, bool]]:
    """Install every missing tool that has an install command. Returns (name, succeeded) per attempt.

    Never called without the person's yes. Does nothing when `VANILLA_SKIP_INSTALL=1` (tests, CI).
    """
    if os.environ.get("VANILLA_SKIP_INSTALL") == "1" and run_fn is None:
        return []
    run = run_fn or _run_installer
    return [(c.name, run(c.install) == 0) for c in checks if c.state == "missing" and c.install]


def _docker_launch_command(system: str) -> list[str] | None:
    if system == "Darwin":
        return ["open", "-g", "-a", "Docker"]
    if system == "Windows":
        candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker" / "Docker Desktop.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Docker" / "Docker" / "Docker Desktop.exe",
        ]
        exe = next((c for c in candidates if c.is_file()), None)
        return [str(exe)] if exe else None
    if shutil.which("systemctl"):
        return ["systemctl", "--user", "start", "docker-desktop"]
    return None


def _launch_detached(cmd: list[str]) -> bool:
    try:
        subprocess.Popen(  # noqa: S603 - fixed, locally resolved commands only
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
        )
        return True
    except OSError:
        return False


def ensure_docker_running(
    *,
    start: bool = True,
    status: DockerStatus | None = None,
    launch_fn: LaunchFn | None = None,
    system: str | None = None,
) -> StartCheck:
    """Report Docker's state and, when it is installed but stopped, start it in the background.

    Never waits for Docker to finish starting: opening Vanilla should not take a minute.
    `VANILLA_SKIP_DOCKER=1` (tests, CI) means Docker is neither inspected nor started.
    """
    if status is None and os.environ.get("VANILLA_SKIP_DOCKER") == "1":
        return StartCheck("Docker", "optional", "Not checked (VANILLA_SKIP_DOCKER is set).")
    current = status if status is not None else inspect_docker_status()
    if not current.installed:
        return StartCheck(
            "Docker", "optional", "Not installed. Only needed for running checks on this computer.", "vanilla setup --apply"
        )
    if current.daemon_running:
        return StartCheck("Docker", "ok", "Running.")
    if not start:
        return StartCheck("Docker", "optional", "Installed but not running.")
    cmd = _docker_launch_command(system or platform.system())
    if cmd and (launch_fn or _launch_detached)(cmd):
        return StartCheck("Docker", "starting", "Starting in the background (ready in about a minute).")
    return StartCheck("Docker", "optional", "Installed but not running, and it could not be started from here.", "Open Docker Desktop")


# ---------------------------------------------------------------------------
# Desktop shortcut
# ---------------------------------------------------------------------------

SHORTCUT_NAMES = {"Darwin": "Vanilla.command", "Windows": "Vanilla.cmd", "Linux": "vanilla.desktop"}


def _sh_quote(path: Path | str) -> str:
    return "'" + str(path).replace("'", "'\"'\"'") + "'"


DEV_MODE_FILENAME = "dev-mode"
HANDOFF_DOC = "docs/dev/mac-first-run.md"
# Passed to Claude on one command line by both launchers: no quotes, %, &, <, >, | or parentheses.
REPAIR_PROMPT = (
    "Vanilla failed to start on this computer with exit code {code}. "
    f"Read {HANDOFF_DOC} for background. Then run uv run vanilla start yourself to see the error, "
    "find the cause, and fix it on a new branch with a pull request. Do not push to main."
)
ASK_FOR_HELP = "Send a photo of the messages above to whoever looks after Vanilla for you."


def dev_mode_marker(home: Path | None = None) -> Path:
    """The file whose presence turns developer mode on. The launcher scripts look for it themselves,
    so the choice still applies when Vanilla is too broken to run."""
    return (home or vanilla_home()) / DEV_MODE_FILENAME


def is_dev_mode(home: Path | None = None) -> bool:
    return dev_mode_marker(home).is_file()


def set_dev_mode(enabled: bool, home: Path | None = None) -> Path:
    marker = dev_mode_marker(home)
    if enabled:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            "Developer mode: when Vanilla fails to start, its Desktop shortcut offers to open Claude on\n"
            "Vanilla's own code. Delete this file, or run `vanilla shortcut --no-dev`, to turn it off.\n",
            encoding="utf-8",
        )
    else:
        marker.unlink(missing_ok=True)
    return marker


def render_posix_launcher(root: Path) -> str:
    """Bash launcher for macOS (`.command`) and Linux.

    If `vanilla start` fails, the window stays open and says so. In developer mode it also offers
    to open Claude on Vanilla's own folder; that offer lives here, in the script, so it still
    works when Vanilla itself does not.
    """
    repair = REPAIR_PROMPT.format(code="$code")
    return "\n".join(
        [
            "#!/bin/bash",
            "# Vanilla launcher — created by `vanilla shortcut`. Safe to delete; run that command to recreate it.",
            'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"',
            f"VANILLA_DIR={_sh_quote(root)}",
            'VANILLA_STATE="${VANILLA_HOME:-$HOME/.vanilla}"',
            'cd "$VANILLA_DIR" || { echo "Vanilla folder not found: $VANILLA_DIR"; read -r -p "Press Enter to close." _; exit 1; }',
            "if ! command -v uv >/dev/null 2>&1; then",
            '  echo "uv is not installed yet. Install it from https://docs.astral.sh/uv/ and open Vanilla again."',
            '  read -r -p "Press Enter to close." _',
            "  exit 1",
            "fi",
            "started=0",
            "while true; do",
            "  uv run vanilla start",
            "  code=$?",
            "  # A special code after an update: run it again with the new version.",
            f'  if [ "$code" -eq {RESTART_EXIT_CODE} ]; then continue; fi',
            '  if [ "$code" -eq 0 ]; then started=1; break; fi',
            "  echo",
            '  echo "Vanilla could not start (code $code)."',
            f'  if [ -f "$VANILLA_STATE/{DEV_MODE_FILENAME}" ] && command -v claude >/dev/null 2>&1; then',
            "    printf 'Open Claude to look at it? [y/N] '",
            '    read -r answer || answer=""',
            '    case "$answer" in',
            "      y | Y | yes | YES)",
            f'        claude "{repair}"',
            '        echo "Trying to start Vanilla again..."',
            "        continue",
            "        ;;",
            "    esac",
            "  else",
            f'    echo "{ASK_FOR_HELP}"',
            "  fi",
            "  break",
            "done",
            'export PATH="$VANILLA_DIR/.venv/bin:$PATH"',
            'cd "$HOME" || true',
            "echo",
            'if [ "$started" -eq 1 ]; then echo "Type  vanilla  and press Enter to see everything you can do."; fi',
            'exec "${SHELL:-/bin/bash}" -i',
            "",
        ]
    )


def render_windows_launcher(root: Path) -> str:
    """Batch launcher for Windows (`.cmd`). Same behaviour as the bash launcher."""
    repair = REPAIR_PROMPT.format(code="%CODE%")
    return "\r\n".join(
        [
            "@echo off",
            "rem Vanilla launcher - created by `vanilla shortcut`. Safe to delete; run that command to recreate it.",
            "title Vanilla",
            f'cd /d "{root}" || (echo Vanilla folder not found: {root} & pause & exit /b 1)',
            "where uv >nul 2>nul || (echo uv is not installed yet. Install it from https://docs.astral.sh/uv/ and open Vanilla again. & pause & exit /b 1)",
            f'set "DEVMARK=%USERPROFILE%\\.vanilla\\{DEV_MODE_FILENAME}"',
            f'if defined VANILLA_HOME set "DEVMARK=%VANILLA_HOME%\\{DEV_MODE_FILENAME}"',
            ":again",
            "uv run vanilla start",
            'set "CODE=%ERRORLEVEL%"',
            "rem A special code after an update: run it again with the new version.",
            f'if "%CODE%"=="{RESTART_EXIT_CODE}" goto again',
            'if "%CODE%"=="0" goto ready',
            "echo.",
            "echo Vanilla could not start, code %CODE%.",
            'if not exist "%DEVMARK%" goto nohelp',
            "where claude >nul 2>nul || goto nohelp",
            'set "ANSWER="',
            "set /p ANSWER=Open Claude to look at it? [y/N] ",
            'if /i not "%ANSWER%"=="y" goto failed',
            f'claude "{repair}"',
            "echo Trying to start Vanilla again...",
            "goto again",
            ":nohelp",
            f"echo {ASK_FOR_HELP}",
            ":failed",
            f'set "PATH={root}\\.venv\\Scripts;%PATH%"',
            'cd /d "%USERPROFILE%"',
            "cmd /k",
            "goto :eof",
            ":ready",
            f'set "PATH={root}\\.venv\\Scripts;%PATH%"',
            'cd /d "%USERPROFILE%"',
            "echo.",
            "echo Type  vanilla  and press Enter to see everything you can do.",
            "cmd /k",
            "",
        ]
    )


def desktop_dir(system: str | None = None) -> Path:
    """The user's Desktop folder, including a Desktop that Windows moved into OneDrive."""
    sysname = system or platform.system()
    if sysname == "Windows":
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            found = Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None
            if found and found.is_dir():
                return found
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif sysname == "Linux" and shutil.which("xdg-user-dir"):
        try:
            proc = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5)
            found = Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None
            if found and found.is_dir():
                return found
        except (OSError, subprocess.TimeoutExpired):
            pass
    return Path.home() / "Desktop"


def _make_executable(path: Path) -> None:
    try:
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass


def create_desktop_shortcut(
    root: Path,
    *,
    desktop: Path | None = None,
    system: str | None = None,
    home: Path | None = None,
) -> Path:
    """Write the double-clickable launcher onto the Desktop and return its path."""
    sysname = system or platform.system()
    target_dir = desktop or desktop_dir(sysname)
    target_dir.mkdir(parents=True, exist_ok=True)
    name = SHORTCUT_NAMES.get(sysname, SHORTCUT_NAMES["Linux"])
    shortcut = target_dir / name

    if sysname == "Windows":
        shortcut.write_text(render_windows_launcher(root), encoding="utf-8", newline="")
        return shortcut

    if sysname == "Darwin":
        shortcut.write_text(render_posix_launcher(root), encoding="utf-8", newline="\n")
        _make_executable(shortcut)
        return shortcut

    # Linux: a `.desktop` entry that opens a terminal on a launcher script kept in Vanilla's home.
    script = (home or vanilla_home()) / "launch-vanilla.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(render_posix_launcher(root), encoding="utf-8", newline="\n")
    _make_executable(script)
    shortcut.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Vanilla\n"
        "Comment=Open the Vanilla cockpit\n"
        f'Exec="{script}"\n'
        "Terminal=true\n",
        encoding="utf-8",
        newline="\n",
    )
    _make_executable(shortcut)
    return shortcut
