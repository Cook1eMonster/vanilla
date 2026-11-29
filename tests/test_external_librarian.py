"""Offline tests for the bridge to an external GPU Librarian (librarian-mcp) and its keyword fallback."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import vanilla.lanes as lanes_module
import vanilla.tools.external_librarian as bridge
from vanilla.agents.base import AgentRunRequest, AgentRunResult
from vanilla.cli import app
from vanilla.config import AgentName, LaneConfig, ProjectConfig, VanillaConfig, save_config
from vanilla.lanes import run_lane
from vanilla.mcp_server import build_mcp_server
from vanilla.system_check import (
    LIBRARIAN_SERVER_FACT,
    detect_setting_drift,
    run_weekly_system_check,
)
from vanilla.tools.external_librarian import (
    ExternalLibrarian,
    ExternalStatus,
    describe_librarian,
    external_librarian_for,
    is_loopback_url,
)
from vanilla.tools.librarian import BuiltinLibrarian

URL = "http://127.0.0.1:8765/mcp"
NOT_INDEXED = "This repository is not indexed by the Librarian: read files directly. (Indexed: or-manager.)"


@pytest.fixture(autouse=True)
def _fresh_bridge_state():
    bridge.reset_caches()
    yield
    bridge.reset_caches()


class FakeServer:
    """Stands in for librarian-mcp's HTTP surface: `GET /health` and `POST /mcp` tool calls."""

    def __init__(self, *, serves: tuple[str, ...] = (), repos: tuple[str, ...] = ("or-manager", "web-guidance")):
        self.serves = serves  # substrings of `repo` this server answers for
        self.repos = list(repos)
        self.down = False
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.health_hits = 0

    def __call__(self, url: str, body: dict[str, Any] | None, timeout: float) -> Any:
        if self.down:
            raise ConnectionRefusedError("nothing listening")
        if body is None:
            assert url == "http://127.0.0.1:8765/health"
            self.health_hits += 1
            return {"ok": True, "repos": self.repos, "engine": {"loaded": True, "gpu": "Test RTX"}}
        assert url == URL and body["method"] == "tools/call" and body["jsonrpc"] == "2.0"
        tool, args = body["params"]["name"], body["params"]["arguments"]
        self.calls.append((tool, args))
        repo = args.get("repo", "")
        if not any(marker in repo for marker in self.serves):
            text = NOT_INDEXED
        elif tool == "index_status":
            text = "or-manager: 40934 chunks, fresh"
        else:
            text = f"backend/app.py:L10-L24\n    def answer(): ...   [{tool}]"
        return {"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": text}], "isError": False}}


def _config(tmp_path: Path, *, mode: str = "external", url: str = URL, remote: str = "") -> VanillaConfig:
    repo = tmp_path / "demo-project"
    (repo / "docs").mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("def keyword_only_answer():\n    return 1\n", encoding="utf-8")
    (repo / "docs" / "guide.md").write_text("# Guide\n\nHow the keyword fallback works.\n", encoding="utf-8")
    cfg = VanillaConfig(project=ProjectConfig(name="demo-project", path=str(repo), remote=remote))
    cfg.tools.librarian_mode = mode  # type: ignore[assignment]
    cfg.tools.external_librarian_url = url
    return cfg


def test_client_sends_one_json_rpc_call_and_names_the_repo():
    server = FakeServer(serves=("demo",))
    lib = ExternalLibrarian(URL, repo="C:/work/demo", http_fn=server)

    text = lib.call("search_code", {"query": "where is x", "limit": None, "exclude_tests": True})
    assert text is not None and "backend/app.py:L10-L24" in text
    tool, args = server.calls[0]
    assert tool == "search_code"
    assert args == {"query": "where is x", "exclude_tests": True, "repo": "C:/work/demo"}  # None values dropped

    # A shelf is addressed by its collection name instead of the project folder.
    lib.call("search_docs", {"query": "dialogs"}, repo="demo-shelf")
    assert server.calls[1][1]["repo"] == "demo-shelf"

    status = lib.health()
    assert status.reachable and status.repos == ["or-manager", "web-guidance"]
    assert status.engine["gpu"] == "Test RTX"
    lib.health()
    assert server.health_hits == 1  # cached for a minute


def test_client_returns_none_and_remembers_when_the_project_is_not_indexed():
    server = FakeServer(serves=())
    now = [1000.0]
    lib = ExternalLibrarian(URL, repo="C:/work/demo", http_fn=server, clock=lambda: now[0])

    assert lib.call("search_code", {"query": "x"}) is None
    assert lib.call("find_symbol", {"name": "y"}) is None
    assert len(server.calls) == 1  # the second question never left the computer
    assert lib.serves_project() is False

    now[0] += bridge.NOT_SERVED_CACHE_SEC + 1  # later, the owner may have added the project
    server.serves = ("demo",)
    assert lib.call("search_code", {"query": "x"}) is not None


def test_client_never_raises_and_backs_off_when_the_server_is_down():
    server = FakeServer(serves=("demo",))
    server.down = True
    now = [50.0]
    lib = ExternalLibrarian(URL, repo="C:/work/demo", http_fn=server, clock=lambda: now[0])

    assert lib.health().reachable is False
    assert lib.call("search_code", {"query": "x"}) is None
    server.down = False
    assert lib.call("search_code", {"query": "x"}) is None  # still backing off: no retry storm
    assert server.calls == []
    now[0] += bridge.UNREACHABLE_CACHE_SEC + 1
    assert lib.call("search_code", {"query": "x"}) is not None

    # Server-side failures and malformed replies also mean "use the built-in Librarian".
    def broken(_url: str, body: dict[str, Any] | None, _timeout: float) -> Any:
        return {"result": {"content": [{"type": "text", "text": "librarian error: RuntimeError: CUDA out of memory"}]}}

    assert ExternalLibrarian(URL, repo="r", http_fn=broken).call("search_code", {"query": "x"}) is None
    assert ExternalLibrarian(URL, repo="r", http_fn=lambda *_a: {"error": {"code": -1}}).call("t", {}) is None
    assert ExternalLibrarian(URL, repo="r", http_fn=lambda *_a: {"result": {"isError": True}}).call("t", {}) is None
    assert ExternalLibrarian(URL, repo="r", http_fn=lambda *_a: ["not", "a", "dict"]).call("t", {}) is None
    # Something else listening on the port is not mistaken for a Librarian.
    assert ExternalLibrarian(URL, repo="r", http_fn=lambda *_a: {"status": "up"}).health().reachable is False


def test_only_external_mode_uses_the_server_and_remote_servers_get_the_git_remote(tmp_path: Path):
    assert external_librarian_for(_config(tmp_path, mode="builtin")) is None
    assert external_librarian_for(_config(tmp_path, mode="disabled")) is None
    assert external_librarian_for(VanillaConfig()) is None  # no project

    local = external_librarian_for(_config(tmp_path))
    assert local is not None and local.repo == str(tmp_path / "demo-project")

    assert is_loopback_url("http://localhost:8765/mcp") and is_loopback_url("http://[::1]:8765/mcp")
    assert not is_loopback_url("http://gpu-box.lan:8765/mcp")
    far_url = "http://gpu-box.lan:8765/mcp"
    remote = "https://github.com/example-owner/demo-project.git"
    far = external_librarian_for(_config(tmp_path, url=far_url, remote=remote))
    assert far is not None and far.repo == remote  # a local folder path means nothing on another machine
    assert external_librarian_for(_config(tmp_path, url=far_url)) is None


def _call(mcp, tool: str, args: dict[str, Any]) -> str:
    async def _run() -> str:
        _, out = await mcp.call_tool(tool, args)
        return out["result"]

    return asyncio.run(_run())


def test_vanilla_tools_forward_to_the_gpu_librarian_and_fall_back_to_keyword_search(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    cfg = _config(tmp_path)
    BuiltinLibrarian(Path(cfg.project.path), home / "librarian" / "demo-project.sqlite").refresh()  # type: ignore[union-attr]

    # 1. The server indexes this project: its answer is returned as is.
    server = FakeServer(serves=("demo-project",))
    monkeypatch.setattr(bridge, "_http_json", server)
    mcp = build_mcp_server(cfg=cfg, home=home)
    assert "[search_code]" in _call(mcp, "search_code", {"query": "keyword_only_answer"})
    assert "[find_symbol]" in _call(mcp, "find_symbol", {"name": "keyword_only_answer"})
    assert "[file_outline]" in _call(mcp, "file_outline", {"path": "app.py"})
    assert "[related_files]" in _call(mcp, "related_files", {"path": "app.py"})
    assert "[search_history]" in _call(mcp, "search_history", {"query": "why"})
    assert "[search_docs]" in _call(mcp, "search_docs", {"query": "fallback"})
    assert all(args["repo"] == cfg.project.path for _tool, args in server.calls)  # type: ignore[union-attr]
    assert ("find_symbol", {"name": "keyword_only_answer", "repo": cfg.project.path}) in server.calls  # type: ignore[union-attr]

    refreshed = json.loads(_call(mcp, "refresh_index", {}))
    assert "indexed" in refreshed and "[refresh_index]" in refreshed["gpu_librarian"]  # both indexes refreshed
    status = json.loads(_call(mcp, "index_status", {}))
    assert status["gpu_librarian"]["running"] is True
    assert status["gpu_librarian"]["answers_for_this_project"] is True
    assert status["project"]["indexed"] is True

    # A shelf the server does not have is answered by the built-in shelf logic, not sent as a bad name.
    before = len(server.calls)
    assert "not installed/configured" in _call(mcp, "search_docs", {"query": "x", "shelf": "no-such-shelf"})
    assert len(server.calls) == before
    # A shelf the server has is asked by collection name.
    _call(mcp, "search_docs", {"query": "dialogs", "shelf": "web-guidance"})
    assert server.calls[-1] == ("search_docs", {"query": "dialogs", "repo": "web-guidance"})

    # 2. The server runs but does not index this project: keyword search answers, from the built-in index.
    bridge.reset_caches()
    monkeypatch.setattr(bridge, "_http_json", FakeServer(serves=()))
    mcp = build_mcp_server(cfg=cfg, home=home)
    hits = json.loads(_call(mcp, "search_code", {"query": "keyword_only_answer"}))
    assert hits[0]["path"] == "app.py"
    assert json.loads(_call(mcp, "index_status", {}))["gpu_librarian"]["answers_for_this_project"] is False

    # 3. The server is not running at all: same keyword answer, no error.
    bridge.reset_caches()
    down = FakeServer()
    down.down = True
    monkeypatch.setattr(bridge, "_http_json", down)
    mcp = build_mcp_server(cfg=cfg, home=home)
    assert json.loads(_call(mcp, "search_code", {"query": "keyword_only_answer"}))[0]["path"] == "app.py"
    assert json.loads(_call(mcp, "index_status", {}))["gpu_librarian"]["running"] is False

    # 4. Built-in mode never contacts the server.
    bridge.reset_caches()
    untouched = FakeServer(serves=("demo-project",))
    monkeypatch.setattr(bridge, "_http_json", untouched)
    cfg.tools.librarian_mode = "builtin"
    mcp = build_mcp_server(cfg=cfg, home=home)
    assert json.loads(_call(mcp, "search_code", {"query": "keyword_only_answer"}))[0]["path"] == "app.py"
    assert "gpu_librarian" not in json.loads(_call(mcp, "index_status", {}))
    assert untouched.calls == [] and untouched.health_hits == 0


class _QuietBackend:
    name = AgentName.CLAUDE

    def find_binary(self) -> str:
        return "fake-agent"

    def build_command(self, req: AgentRunRequest) -> list[str]:
        return ["fake-agent"]

    def run(self, req: AgentRunRequest) -> AgentRunResult:
        return AgentRunResult(agent=self.name, command=["fake-agent"], returncode=0, stdout="ok", stderr="", duration_sec=0.1)


def test_lane_asks_the_gpu_librarian_to_refresh_and_keeps_the_keyword_index_fresh(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    cfg = _config(tmp_path)
    repo = Path(cfg.project.path)  # type: ignore[union-attr]
    (repo / "docs" / "build-queue.md").write_text("- [ ] A1 | build | default | Do the task\n", encoding="utf-8")
    cfg.lanes = [LaneConfig(name="primary", folder=str(repo), queue_file="docs/build-queue.md")]
    cfg.resource_guard.enabled = False

    server = FakeServer(serves=("demo-project",))
    monkeypatch.setattr(bridge, "_http_json", server)
    monkeypatch.setattr(lanes_module, "get_backend", lambda _agent: _QuietBackend())

    assert run_lane(cfg, "primary", once=True, home=home, log_fn=lambda _m: None) == 0
    assert ("refresh_index", {"repo": str(repo)}) in server.calls
    assert (home / "librarian" / "demo-project.sqlite").exists()  # the fallback index is maintained too

    # A dead server never stops a lane.
    bridge.reset_caches()
    server.down = True
    assert run_lane(cfg, "primary", once=True, home=home, log_fn=lambda _m: None) == 0


def test_describe_librarian_and_the_switch_command(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))

    assert describe_librarian(_config(tmp_path, mode="builtin"))[0] == "keyword"
    assert describe_librarian(_config(tmp_path, mode="disabled"))[0] == "disabled"

    cfg = _config(tmp_path)
    state, detail = describe_librarian(cfg, http_fn=FakeServer(serves=("demo-project",)))
    assert state == "gpu" and "Test RTX" in detail

    bridge.reset_caches()
    state, detail = describe_librarian(cfg, http_fn=FakeServer(serves=()))
    assert state == "fallback" and "does not index this project" in detail and "or-manager" in detail

    bridge.reset_caches()
    down = FakeServer()
    down.down = True
    state, detail = describe_librarian(cfg, http_fn=down)
    assert state == "fallback" and "not running" in detail

    # `vanilla tools librarian external` switches the mode and says what is answering.
    builtin_cfg = _config(tmp_path, mode="builtin")
    save_config(builtin_cfg, home=home)
    bridge.reset_caches()
    monkeypatch.setattr(bridge, "_http_json", FakeServer(serves=("demo-project",)))
    runner = CliRunner()
    shown = runner.invoke(app, ["tools", "librarian"])
    assert shown.exit_code == 0 and "Built-in keyword search" in shown.output
    switched = runner.invoke(app, ["tools", "librarian", "external"])
    assert switched.exit_code == 0, switched.output
    assert "Librarian mode set to `external`" in switched.output and "GPU Librarian" in switched.output
    assert runner.invoke(app, ["tools", "librarian", "turbo"]).exit_code == 1


def test_system_check_reports_the_gpu_librarian_server(tmp_path: Path):
    home = tmp_path / "vhome"
    cfg = _config(tmp_path, mode="builtin")
    running = lambda _url: ExternalStatus(True, repos=["or-manager"])  # noqa: E731
    stopped = lambda _url: ExternalStatus(False)  # noqa: E731
    common = {"home": home, "hw": cfg.hardware, "env": cfg.environment, "packages_fn": lambda _n: {}}

    first = run_weekly_system_check(cfg, librarian_probe=running, today="2026-02-06", **common).read_text(encoding="utf-8")
    assert f"**{LIBRARIAN_SERVER_FACT}:** running" in first
    assert "Librarian mode:** builtin (GPU Librarian server: running)" in first
    # The server is running but Vanilla is on keyword search: say so, with the one command that fixes it.
    assert "**Librarian mode:** builtin (keyword search) → external" in first
    assert "`vanilla tools librarian external`" in first

    later = run_weekly_system_check(cfg, librarian_probe=stopped, today="2026-02-13", **common).read_text(encoding="utf-8")
    assert f"**{LIBRARIAN_SERVER_FACT}:** running → not running" in later
    assert "fall back to built-in keyword search" in later

    # In external mode there is nothing to suggest.
    cfg.tools.librarian_mode = "external"
    assert detect_setting_drift(cfg, cfg.hardware, librarian_server_running=True) == []
