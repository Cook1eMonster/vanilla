"""Managed GPU Librarian: Vanilla installs, configures and starts `librarian-mcp` on this computer.

Without this, using the GPU Librarian means cloning a second repository, writing its `repos.yaml`
by hand, and starting its server. Here Vanilla does all three:

  - the checkout lives in `~/.vanilla/managed-librarian/librarian-mcp` (never inside a project);
  - `repos.yaml` is generated from Vanilla's own config, so it always describes THIS computer;
  - the server is started in the background, on this computer only, and never twice.

Nothing is downloaded unless the person agrees: the models are several GB. If any step fails,
the built-in keyword Librarian keeps answering.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from vanilla.config import VanillaConfig, vanilla_home
from vanilla.tools.external_librarian import ExternalStatus, is_loopback_url, probe_librarian_server

MANAGED_DIRNAME = "managed-librarian"
SIBLING_REPO_NAME = "librarian-mcp"

RunFn = Callable[[list[str], Path | None, int], tuple[int, str]]
"""(command, working folder, timeout seconds) -> (exit code, combined output)."""
LaunchFn = Callable[[list[str], Path], bool]
"""(command, log file) -> started? Starts a background process that outlives this one."""
ProbeFn = Callable[[str], ExternalStatus]

# Never indexed, whatever the project.
DEFAULT_SKIP = [
    "**/node_modules/**",
    "**/.venv/**",
    "**/venv/**",
    "**/dist/**",
    "**/build/**",
    "**/.next/**",
    "**/__pycache__/**",
    "**/*.min.js",
    "**/*.lock",
    "**/package-lock.json",
]
DEFAULT_KINDS = {
    "archive": ["openspec/changes/archive/**"],
    "spec": ["openspec/**"],
    "test": ["tests/**", "**/tests/**", "**/test_*.py", "**/*.test.ts", "**/*.test.tsx", "**/*.spec.ts", "**/*.spec.tsx"],
    "doc": ["docs/**", "*.md", "**/*.md"],
}


@dataclass
class ManagedResult:
    ok: bool
    detail: str


def managed_root(home: Path | None = None) -> Path:
    return (home or vanilla_home()) / MANAGED_DIRNAME


def checkout_dir(home: Path | None = None) -> Path:
    return managed_root(home) / SIBLING_REPO_NAME


def config_path(home: Path | None = None) -> Path:
    return managed_root(home) / "repos.yaml"


def data_dir(home: Path | None = None) -> Path:
    return managed_root(home) / "data"


def log_path(home: Path | None = None) -> Path:
    return managed_root(home) / "server.log"


def collection_name(cfg: VanillaConfig, project_name: str | None = None) -> str:
    """The name a project is indexed under on the managed server (letters, digits and dashes)."""
    raw = project_name or (cfg.project.name if cfg.project else "project")
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return slug or "project"


def _run(cmd: list[str], cwd: Path | None, timeout: int) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def default_repo_url(vanilla_root: Path | None, *, run_fn: RunFn | None = None) -> str:
    """Where to get the Librarian from: the sibling of the repository Vanilla itself came from.

    Vanilla cloned from `.../<owner>/vanilla.git` looks for `.../<owner>/librarian-mcp.git`.
    No address is written into Vanilla's source.
    """
    if vanilla_root is None:
        return ""
    rc, origin = (run_fn or _run)(["git", "-C", str(vanilla_root), "remote", "get-url", "origin"], None, 10)
    origin = origin.strip()
    if rc != 0 or not origin:
        return ""
    stem = origin[: -len(".git")] if origin.endswith(".git") else origin
    base, sep, _name = stem.rstrip("/").rpartition("/")
    if not sep:
        base, sep, _name = stem.rpartition(":")  # git@github.com:owner/vanilla
    return f"{base}{sep}{SIBLING_REPO_NAME}.git" if sep else ""


def is_installed(home: Path | None = None) -> bool:
    root = checkout_dir(home)
    return (root / "pyproject.toml").is_file() and (root / ".venv").exists()


def _server_address(cfg: VanillaConfig) -> tuple[str, int] | None:
    """Host and port for the managed server, or None when the configured address is another computer."""
    url = cfg.tools.external_librarian_url.strip()
    if not url or not is_loopback_url(url):
        return None
    parts = urlsplit(url)
    return (parts.hostname or "127.0.0.1"), (parts.port or 8765)


def render_repos_yaml(cfg: VanillaConfig, home: Path | None = None) -> str:
    """`repos.yaml` for this computer, built from Vanilla's config.

    A project that is a git repository is indexed from its own local commits (no login, no
    network), which also gives the Librarian its history. Anything else is indexed as a folder.
    Reference shelves keep the names Vanilla's tools already use.
    """
    address = _server_address(cfg) or ("127.0.0.1", 8765)
    repos: dict[str, dict[str, object]] = {}

    all_projects = cfg.list_projects() or ([cfg.project] if cfg.project else [])
    for proj in all_projects:
        project_path = Path(proj.path).expanduser()
        entry: dict[str, object] = {"stage": "auto", "skip": list(DEFAULT_SKIP), "kinds": dict(DEFAULT_KINDS)}
        if (project_path / ".git").exists():
            entry["remote"] = project_path.as_posix()
            entry["default_branch"] = proj.default_branch
            entry["fetch_pr_text"] = False
        else:
            entry["folder"] = project_path.as_posix()
            entry["kinds"] = {**DEFAULT_KINDS, "app": ["**"]}  # in a plain folder, code is code and not "doc"
        repos[collection_name(cfg, proj.name)] = entry

    for shelf_name in cfg.tools.shelves:
        shelf_path = cfg.tools.resolve_shelf_path(shelf_name)
        if shelf_path and shelf_name not in repos:
            repos[shelf_name] = {"stage": "mature", "folder": shelf_path.as_posix(), "skip": ["**/*.json"]}

    doc = {
        "server": {"host": address[0], "port": address[1], "idle_unload_minutes": 30},
        "search": {"candidates": 40, "pool": 60},
        "data_dir": data_dir(home).as_posix(),
        "repos": repos,
    }
    header = (
        "# Generated by Vanilla (`vanilla tools librarian install`). Rewritten each time Vanilla starts,\n"
        "# so edit Vanilla's config, not this file.\n"
    )
    return header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def write_repos_yaml(cfg: VanillaConfig, home: Path | None = None) -> tuple[Path, bool]:
    """Write the generated config. Returns (path, changed) so a caller can tell the server to restart."""
    path = config_path(home)
    new_text = render_repos_yaml(cfg, home)
    old_text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if new_text != old_text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new_text, encoding="utf-8")
    return path, new_text != old_text


def install(
    cfg: VanillaConfig,
    *,
    repo_url: str,
    home: Path | None = None,
    run_fn: RunFn | None = None,
) -> ManagedResult:
    """Download the Librarian and its dependencies into Vanilla's home, and write its config.

    The models themselves (several GB) download later, the first time a search runs.
    """
    run = run_fn or _run
    if _server_address(cfg) is None:
        return ManagedResult(False, "The Librarian address in Vanilla's config points to another computer, so nothing is installed here.")
    if not repo_url:
        return ManagedResult(False, "Could not work out where to download the Librarian from. Set `managed_librarian.repo_url` in config.yaml.")
    if not shutil.which("uv") and run_fn is None:
        return ManagedResult(False, "uv is not installed, so the Librarian cannot be installed.")

    target = checkout_dir(home)
    if not (target / "pyproject.toml").is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        rc, out = run(["git", "clone", "--quiet", repo_url, str(target)], None, 600)
        if rc != 0:
            return ManagedResult(
                False,
                "Could not download the Librarian. If its repository is private, this computer's GitHub "
                f"login needs access to it. ({out[-200:]})",
            )

    rc, out = run(["uv", "sync", "--project", str(target)], target, 1800)
    if rc != 0:
        return ManagedResult(False, f"The Librarian was downloaded but its dependencies could not be installed. ({out[-300:]})")

    write_repos_yaml(cfg, home)
    return ManagedResult(True, f"The Librarian is installed in {target}.")


def server_command(home: Path | None = None) -> list[str]:
    return [
        "uv", "run", "--project", str(checkout_dir(home)),
        "librarian", "--config", str(config_path(home)), "serve",
    ]  # fmt: skip


def index_command(cfg: VanillaConfig, home: Path | None = None) -> list[str]:
    return [
        "uv", "run", "--project", str(checkout_dir(home)),
        "librarian", "--config", str(config_path(home)), "refresh", collection_name(cfg),
    ]  # fmt: skip


def _launch_detached(cmd: list[str], log_file: Path) -> bool:
    """Start a process that keeps running after Vanilla exits, with its output in a log file."""
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log = log_file.open("ab")
        kwargs: dict[str, object] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(  # noqa: S603 - fixed command built from Vanilla's own paths
            cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kwargs  # type: ignore[arg-type]
        )
        return True
    except OSError:
        return False


def project_is_indexed(cfg: VanillaConfig, home: Path | None = None) -> bool:
    return (data_dir(home) / collection_name(cfg) / "index.db").is_file()


def ensure_server_running(
    cfg: VanillaConfig,
    *,
    home: Path | None = None,
    probe_fn: ProbeFn | None = None,
    launch_fn: LaunchFn | None = None,
) -> tuple[str, str]:
    """Make sure the managed Librarian is up, and that this project gets indexed.

    Returns (state, sentence) with state "ok" | "starting" | "optional". Never waits: the server
    and the first index both run in the background, and keyword search answers until they are ready.
    Does nothing when `VANILLA_SKIP_EXTERNAL_LIBRARIAN=1` (tests, CI).
    """
    if os.environ.get("VANILLA_SKIP_EXTERNAL_LIBRARIAN") == "1" and launch_fn is None:
        return "optional", "Not checked (VANILLA_SKIP_EXTERNAL_LIBRARIAN is set)."
    if not is_installed(home):
        return "optional", "Not installed on this computer. Run `vanilla tools librarian install`."
    if _server_address(cfg) is None:
        return "optional", "The configured Librarian is on another computer; nothing is started here."

    _path, config_changed = write_repos_yaml(cfg, home)
    launch = launch_fn or _launch_detached
    status = (probe_fn or probe_librarian_server)(cfg.tools.external_librarian_url)

    if not status.reachable:
        if launch(server_command(home), log_path(home)):
            return "starting", "Starting in the background. Keyword search answers until it is ready."
        return "optional", f"Could not be started. See {log_path(home)}."

    name = collection_name(cfg)
    if name not in status.repos:
        why = "its list of projects changed" if config_changed else "it was started before this project was added"
        return "optional", f"Running, but it does not know this project yet because {why}. Restart the computer or stop the Librarian, then open Vanilla again."
    if not project_is_indexed(cfg, home):
        if launch(index_command(cfg, home), managed_root(home) / "index.log"):
            return "starting", "Running. Reading this project for the first time in the background (the first time also downloads the models)."
        return "optional", "Running, but the first index could not be started."
    return "ok", "Running and indexing this project."
