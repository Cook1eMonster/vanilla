"""Self-update: is this copy of Vanilla behind `main` on GitHub, and bring it up to date.

Vanilla is installed as a git checkout (`git clone` + `uv sync`). Updating means moving that
checkout forward to exactly what the owner pushed to the default branch, and nothing else:

  - fast-forward only: the copy either becomes identical to `main`, or is left untouched;
  - never when the copy has local changes, its own commits, or sits on another branch;
  - dependencies come from the committed `uv.lock`, installed by `uv sync`.

Checking is read-only (`git fetch`). Nothing is installed until the person says "update".
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

RESTART_EXIT_CODE = 75  # tells the launcher script: updated, start me again with the new code
DEFAULT_BRANCH = "main"
FETCH_TIMEOUT_SEC = 20
MAX_LISTED_CHANGES = 6

GitFn = Callable[[list[str], int], tuple[int, str]]
"""(git arguments, timeout seconds) -> (exit code, combined output)."""
SyncFn = Callable[[Path], tuple[int, str]]


@dataclass
class UpdateStatus:
    state: str  # up_to_date | update_available | development_copy | local_changes | offline | not_git
    detail: str
    current: str = ""  # short commit and date of this copy
    latest: str = ""  # short commit and date of main on GitHub
    behind: int = 0
    changes: list[str] = field(default_factory=list)  # newest first, at most MAX_LISTED_CHANGES

    @property
    def update_available(self) -> bool:
        return self.state == "update_available"


@dataclass
class UpdateResult:
    updated: bool
    detail: str
    dependencies_synced: bool = False


def install_root() -> Path | None:
    """The folder Vanilla was cloned into, or None when it was not installed from a git checkout."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / ".git").exists() and (root / "pyproject.toml").is_file() else None


def _git_runner(root: Path) -> GitFn:
    def _run(args: list[str], timeout: int) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                ["git", "--no-optional-locks", "-C", str(root), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                # Never stop to ask for a password: an update check must not hang a launch.
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    return _run


def _describe(git: GitFn, ref: str) -> str:
    rc, out = git(["log", "-1", "--format=%h (%cd)", "--date=format:%d %b %Y", ref], 10)
    return out if rc == 0 else ""


def check_for_update(
    root: Path | None = None,
    *,
    branch: str = DEFAULT_BRANCH,
    fetch: bool = True,
    git_fn: GitFn | None = None,
) -> UpdateStatus:
    """Compare this copy with `origin/<branch>`. Read-only apart from `git fetch`."""
    resolved = root if root is not None else install_root()
    if resolved is None:
        return UpdateStatus("not_git", "This copy of Vanilla was not installed with git, so it cannot update itself.")
    git = git_fn or _git_runner(resolved)

    rc, current_branch = git(["rev-parse", "--abbrev-ref", "HEAD"], 10)
    if rc != 0:
        return UpdateStatus("not_git", "This copy of Vanilla is not a git checkout, so it cannot update itself.")
    current = _describe(git, "HEAD")

    if current_branch != branch:
        return UpdateStatus(
            "development_copy",
            f"This is a development copy (branch `{current_branch}`), so updates are left to you.",
            current=current,
        )

    if fetch:
        rc, out = git(["fetch", "--quiet", "origin", branch], FETCH_TIMEOUT_SEC)
        if rc != 0:
            return UpdateStatus(
                "offline",
                "Could not reach GitHub to look for updates (no internet, or no access to the repository).",
                current=current,
            )

    upstream = f"origin/{branch}"
    rc_behind, behind_txt = git(["rev-list", "--count", f"HEAD..{upstream}"], 10)
    rc_ahead, ahead_txt = git(["rev-list", "--count", f"{upstream}..HEAD"], 10)
    if rc_behind != 0 or rc_ahead != 0:
        return UpdateStatus("offline", "Could not compare this copy with GitHub yet.", current=current)
    behind, ahead = int(behind_txt or 0), int(ahead_txt or 0)
    latest = _describe(git, upstream)

    if behind == 0:
        return UpdateStatus("up_to_date", "Vanilla is up to date.", current=current, latest=latest)

    _rc, dirty = git(["status", "--porcelain", "--untracked-files=no"], 10)
    if ahead > 0 or dirty.strip():
        why = "has commits of its own" if ahead > 0 else "has files that were changed by hand"
        return UpdateStatus(
            "local_changes",
            f"An update exists, but this copy {why}, so it is not updated automatically. "
            "Nothing was touched; ask whoever maintains Vanilla for you.",
            current=current,
            latest=latest,
            behind=behind,
        )

    _rc, subjects = git(["log", f"--max-count={MAX_LISTED_CHANGES}", "--format=%s", f"HEAD..{upstream}"], 10)
    return UpdateStatus(
        "update_available",
        f"An update is available: {behind} change{'s' if behind != 1 else ''} since your version.",
        current=current,
        latest=latest,
        behind=behind,
        changes=[ln.strip() for ln in subjects.splitlines() if ln.strip()],
    )


def _uv_sync(root: Path) -> tuple[int, str]:
    uv = shutil.which("uv")
    if not uv:
        return 1, "uv was not found"
    try:
        proc = subprocess.run(
            [uv, "sync", "--project", str(root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
        )
        return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def apply_update(
    root: Path | None = None,
    *,
    branch: str = DEFAULT_BRANCH,
    git_fn: GitFn | None = None,
    sync_fn: SyncFn | None = None,
) -> UpdateResult:
    """Move this copy forward to `origin/<branch>` and install its dependencies.

    Re-checks first, so it is safe to call directly. The checkout changes only by fast-forward:
    if that is not possible, nothing changes at all.
    """
    resolved = root if root is not None else install_root()
    status = check_for_update(resolved, branch=branch, git_fn=git_fn)
    if not status.update_available or resolved is None:
        return UpdateResult(False, status.detail)
    git = git_fn or _git_runner(resolved)

    rc, out = git(["merge", "--ff-only", "--quiet", f"origin/{branch}"], 120)
    if rc != 0:
        return UpdateResult(False, f"The update could not be applied cleanly, so nothing was changed. ({out[:200]})")

    rc_sync, _out = (sync_fn or _uv_sync)(resolved)
    now = _describe(git, "HEAD")
    if rc_sync != 0:
        # The code is updated; the launcher's next `uv run` installs what is missing.
        return UpdateResult(
            True,
            f"Updated to {now}. Close this window and open Vanilla again to finish installing.",
            dependencies_synced=False,
        )
    return UpdateResult(True, f"Updated to {now}.", dependencies_synced=True)
