"""Offline tests for the managed GPU Librarian: install, per-machine config, background start."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

import vanilla.cli as cli_module
import vanilla.tools.external_librarian as bridge
from vanilla.cli import app
from vanilla.config import (
    HardwareProfile,
    LibrarianProfile,
    ProjectConfig,
    ShelfConfig,
    VanillaConfig,
    load_config,
    save_config,
)
from vanilla.launcher import StartCheck
from vanilla.managed_librarian import (
    ManagedResult,
    checkout_dir,
    collection_name,
    config_path,
    data_dir,
    default_repo_url,
    ensure_server_running,
    index_command,
    install,
    is_installed,
    render_repos_yaml,
    server_command,
    write_repos_yaml,
)
from vanilla.tools.external_librarian import ExternalStatus, external_librarian_for
from vanilla.updater import UpdateStatus


@pytest.fixture(autouse=True)
def _fresh_bridge_state():
    bridge.reset_caches()
    yield
    bridge.reset_caches()


def _project(tmp_path: Path, *, git: bool = True, name: str = "My First App!") -> VanillaConfig:
    repo = tmp_path / "project"
    repo.mkdir(parents=True, exist_ok=True)
    if git:
        (repo / ".git").mkdir(exist_ok=True)
    return VanillaConfig(project=ProjectConfig(name=name, path=str(repo), default_branch="main"))


def _fake_install(home: Path) -> None:
    root = checkout_dir(home)
    (root / ".venv").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='librarian-mcp'\n", encoding="utf-8")


def test_download_address_is_the_sibling_of_vanillas_own_origin(tmp_path: Path):
    def origin(url: str):
        return lambda cmd, _cwd, _t: (0, url)

    assert (
        default_repo_url(tmp_path, run_fn=origin("https://github.com/example-owner/vanilla.git\n"))
        == "https://github.com/example-owner/librarian-mcp.git"
    )
    assert (
        default_repo_url(tmp_path, run_fn=origin("https://github.com/example-owner/vanilla"))
        == "https://github.com/example-owner/librarian-mcp.git"
    )
    assert (
        default_repo_url(tmp_path, run_fn=origin("git@github.com:example-owner/vanilla.git"))
        == "git@github.com:example-owner/librarian-mcp.git"
    )
    assert default_repo_url(tmp_path, run_fn=lambda *_a: (1, "no remote")) == ""
    assert default_repo_url(None) == ""


def test_generated_config_describes_this_computer_and_this_project(tmp_path: Path):
    home = tmp_path / "vhome"
    shelf = tmp_path / "guide"
    shelf.mkdir()
    cfg = _project(tmp_path)
    cfg.tools.shelves = {"web-guidance": ShelfConfig(folder=str(shelf)), "missing": ShelfConfig(folder=str(tmp_path / "nope"))}

    assert collection_name(cfg) == "my-first-app"
    doc = yaml.safe_load(render_repos_yaml(cfg, home))
    assert doc["server"] == {"host": "127.0.0.1", "port": 8765, "idle_unload_minutes": 30}
    assert doc["data_dir"] == data_dir(home).as_posix()

    project = doc["repos"]["my-first-app"]
    # A git project is indexed from its own local commits: no login, no network, and it has history.
    assert project["remote"] == (tmp_path / "project").as_posix()
    assert project["default_branch"] == "main" and project["fetch_pr_text"] is False
    assert "folder" not in project and "**/node_modules/**" in project["skip"]
    # Shelves keep the names Vanilla's tools already use; a shelf missing from disk is left out.
    assert doc["repos"]["web-guidance"]["folder"] == shelf.as_posix()
    assert "missing" not in doc["repos"]
    # Nothing about any other computer or project leaks in.
    assert set(doc["repos"]) == {"my-first-app", "web-guidance"}

    # A project that is not a git repository is indexed as a folder, with code still counted as code.
    plain = yaml.safe_load(render_repos_yaml(_project(tmp_path / "other", git=False), home))
    entry = plain["repos"]["my-first-app"]
    assert entry["folder"].endswith("/project") and "remote" not in entry
    assert entry["kinds"]["app"] == ["**"]

    # A custom port in Vanilla's config is the port the server is told to use.
    cfg.tools.external_librarian_url = "http://localhost:9911/mcp"
    assert yaml.safe_load(render_repos_yaml(cfg, home))["server"]["port"] == 9911

    path, changed = write_repos_yaml(cfg, home)
    assert path == config_path(home) and changed is True
    assert write_repos_yaml(cfg, home)[1] is False  # rewriting identical content is not a change


def test_install_downloads_once_installs_dependencies_and_reports_failures_plainly(tmp_path: Path):
    home = tmp_path / "vhome"
    cfg = _project(tmp_path)
    url = "https://github.com/example-owner/librarian-mcp.git"
    calls: list[list[str]] = []

    def ok(cmd: list[str], _cwd: Path | None, _timeout: int) -> tuple[int, str]:
        calls.append(cmd)
        if cmd[:2] == ["git", "clone"]:
            target = Path(cmd[-1])
            target.mkdir(parents=True)
            (target / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        return 0, ""

    result = install(cfg, repo_url=url, home=home, run_fn=ok)
    assert result.ok and str(checkout_dir(home)) in result.detail
    assert calls[0] == ["git", "clone", "--quiet", url, str(checkout_dir(home))]
    assert calls[1] == ["uv", "sync", "--project", str(checkout_dir(home))]
    assert config_path(home).is_file()

    # Installing again does not download again.
    calls.clear()
    assert install(cfg, repo_url=url, home=home, run_fn=ok).ok
    assert [c[:2] for c in calls] == [["uv", "sync"]]

    # A private repository this computer cannot read: said plainly, nothing half-installed.
    denied_home = tmp_path / "denied"
    denied = install(cfg, repo_url=url, home=denied_home, run_fn=lambda *_a: (128, "fatal: repository not found"))
    assert denied.ok is False and "needs access" in denied.detail
    assert not config_path(denied_home).exists()

    assert "dependencies" in install(
        cfg, repo_url=url, home=home, run_fn=lambda cmd, *_a: (1, "boom") if cmd[0] == "uv" else (0, "")
    ).detail
    assert install(cfg, repo_url="", home=home, run_fn=ok).ok is False

    # A Librarian address on another computer is never managed from here.
    cfg.tools.external_librarian_url = "http://gpu-box.lan:8765/mcp"
    assert "another computer" in install(cfg, repo_url=url, home=home, run_fn=ok).detail


def test_server_is_started_once_and_the_first_index_follows(tmp_path: Path):
    home = tmp_path / "vhome"
    cfg = _project(tmp_path)
    launched: list[list[str]] = []
    launch = lambda cmd, _log: launched.append(cmd) or True  # noqa: E731
    down = lambda _url: ExternalStatus(False)  # noqa: E731
    up_without_project = lambda _url: ExternalStatus(True, repos=["something-else"])  # noqa: E731
    up = lambda _url: ExternalStatus(True, repos=["my-first-app"])  # noqa: E731

    # Not installed: nothing is started.
    state, sentence = ensure_server_running(cfg, home=home, probe_fn=down, launch_fn=launch)
    assert state == "optional" and "vanilla tools librarian install" in sentence and launched == []

    _fake_install(home)
    assert is_installed(home)

    # Installed but not running: started in the background, with the generated config.
    state, sentence = ensure_server_running(cfg, home=home, probe_fn=down, launch_fn=launch)
    assert state == "starting" and "Keyword search answers" in sentence
    assert launched == [server_command(home)]
    assert launched[0][-3:] == ["--config", str(config_path(home)), "serve"]
    assert config_path(home).is_file()

    # Already running and knows the project, but has never read it: the first index starts, once.
    launched.clear()
    state, sentence = ensure_server_running(cfg, home=home, probe_fn=up, launch_fn=launch)
    assert state == "starting" and launched == [index_command(cfg, home)]
    assert launched[0][-2:] == ["refresh", "my-first-app"]

    # Indexed: nothing more to start. The server is never launched twice.
    (data_dir(home) / "my-first-app").mkdir(parents=True)
    (data_dir(home) / "my-first-app" / "index.db").write_bytes(b"x")
    launched.clear()
    assert ensure_server_running(cfg, home=home, probe_fn=up, launch_fn=launch) == ("ok", "Running and indexing this project.")
    assert launched == []

    # Running from before this project existed: say what to do, start nothing.
    state, sentence = ensure_server_running(cfg, home=home, probe_fn=up_without_project, launch_fn=launch)
    assert state == "optional" and "does not know this project yet" in sentence and launched == []

    # A failed start is reported, never raised.
    state, sentence = ensure_server_running(cfg, home=home, probe_fn=down, launch_fn=lambda *_a: False)
    assert state == "optional" and "Could not be started" in sentence


def test_skip_flag_means_no_server_is_probed_or_started(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_EXTERNAL_LIBRARIAN", "1")
    home = tmp_path / "vhome"
    _fake_install(home)
    probed: list[str] = []
    monkeypatch.setattr("vanilla.managed_librarian.probe_librarian_server", lambda url: probed.append(url) or ExternalStatus(False))
    monkeypatch.setattr("vanilla.managed_librarian._launch_detached", lambda *_a: pytest.fail("must not launch"))
    state, sentence = ensure_server_running(_project(tmp_path), home=home)
    assert state == "optional" and "Not checked" in sentence and probed == []


def test_bridge_addresses_a_managed_collection_by_name(tmp_path: Path):
    cfg = _project(tmp_path)
    cfg.tools.librarian_mode = "external"
    assert external_librarian_for(cfg).repo == str(tmp_path / "project")  # type: ignore[union-attr]
    cfg.tools.external_librarian_repo = "my-first-app"
    assert external_librarian_for(cfg).repo == "my-first-app"  # type: ignore[union-attr]


def test_install_command_and_the_one_time_offer_at_start(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_DOCKER", "1")
    monkeypatch.setattr(cli_module, "check_core_tools", lambda _cfg: [StartCheck("git", "ok", "saves your work")])
    monkeypatch.setattr(cli_module, "ensure_docker_running", lambda **_k: StartCheck("Docker", "optional", "stubbed"))
    monkeypatch.setattr(cli_module, "cmd_dash", lambda: None)
    monkeypatch.setattr(cli_module, "check_for_update", lambda *_a: UpdateStatus("up_to_date", "Vanilla is up to date."))
    monkeypatch.setattr(cli_module, "install_root", lambda: tmp_path)
    monkeypatch.setattr(cli_module, "default_librarian_repo_url", lambda _root: "https://github.com/example-owner/librarian-mcp.git")
    installs: list[str] = []
    started: list[str] = []
    monkeypatch.setattr(
        cli_module,
        "install_managed_librarian",
        lambda _cfg, repo_url: installs.append(repo_url) or ManagedResult(True, "The Librarian is installed."),
    )
    monkeypatch.setattr(
        cli_module,
        "ensure_librarian_server_running",
        lambda _cfg: started.append("x") or ("starting", "Starting in the background."),
    )

    capable = _project(tmp_path)
    capable.onboarded = True
    capable.hardware = HardwareProfile(ram_total_gb=16.0, recommended_librarian_profile=LibrarianProfile.HYBRID_GPU_FULL)
    save_config(capable, home=home)
    runner = CliRunner()

    # Without a person at the keyboard nothing is offered or installed.
    assert runner.invoke(app, ["start"]).exit_code == 0 and installs == []
    assert load_config(home).managed_librarian.enabled is None

    # Saying no is remembered, so the question is asked only once.
    monkeypatch.setattr(cli_module, "_stdin_is_interactive", lambda: True)
    declined = runner.invoke(app, ["start"], input="n\n")
    assert "about 5 GB of downloads" in declined.output and installs == []
    assert load_config(home).managed_librarian.enabled is False
    assert "Install it now?" not in runner.invoke(app, ["start"]).output

    # Saying yes installs it, switches Vanilla to it by name, and starts it.
    save_config(capable, home=home)
    accepted = runner.invoke(app, ["start"], input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert installs == ["https://github.com/example-owner/librarian-mcp.git"] and started == ["x"]
    saved = load_config(home)
    assert saved.managed_librarian.enabled is True
    assert saved.tools.librarian_mode == "external" and saved.tools.external_librarian_repo == "my-first-app"

    # From then on every start makes sure it is running, and shows it in the checklist.
    started.clear()
    again = runner.invoke(app, ["start"])
    assert started == ["x"] and "Librarian" in again.output and "Install it now?" not in again.output

    # A computer whose hardware did not qualify is never asked.
    modest = _project(tmp_path)
    modest.onboarded = True
    save_config(modest, home=home)
    assert "Install it now?" not in runner.invoke(app, ["start"]).output

    # The explicit command works on any computer, and a failed install changes nothing.
    monkeypatch.setattr(cli_module, "install_managed_librarian", lambda _cfg, repo_url: ManagedResult(False, "Could not download the Librarian."))
    failed = runner.invoke(app, ["tools", "librarian", "install"])
    assert failed.exit_code == 1 and "keyword search keeps answering" in failed.output
    assert load_config(home).tools.librarian_mode == "builtin"
